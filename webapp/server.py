"""Serve the LPAB interpreter UI on the current Windows device."""

import argparse
import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote
from urllib.request import urlopen
import webbrowser

from aiohttp import WSMsgType, web
import psutil

from caption_dock_host import CaptionDock, console_python
from english_asr import available as english_available
from phone_relay import PhoneRelay
from pipe_protocol import AUDIO, CONTROL, HEADER, PACKET_BYTES, frame, unpack_header

HERE = Path(__file__).resolve().parent
STATIC = HERE / "web"
ENGINE_HOME = HERE.parent / "desktop"
APP_DATA = Path(os.environ["LOCALAPPDATA"]) / "LPABLiveInterpreter"
RECORDS = Path.home() / "Documents" / "法律课同传" / "字幕记录"
RECORD_NAME = re.compile(r"法律课同传_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}-\d{6}\.csv")
SERVICE_ID = "lpab-live-web"
LOGGER = logging.getLogger(__name__)


def record_metadata(path, stat):
    return {
        "name": path.name,
        "download": "/api/records/" + quote(path.name),
        "modified": stat.st_mtime,
        "size": stat.st_size,
    }


async def relay_output(process, socket, phones, dock, mode):
    sent_finished = False
    while True:
        try:
            header = await process.stdout.readexactly(HEADER.size)
            kind, size = unpack_header(header)
            payload = await process.stdout.readexactly(size)
        except asyncio.IncompleteReadError:
            break
        if kind == AUDIO:
            if mode == "voice":
                phones.audio(payload)
                await socket.send_bytes(payload)
        else:
            event = json.loads(payload)
            phones.event(event)
            if event["type"] == "ready":
                dock.observe({"type": "status", "value": "正在生成字幕"})
            elif event["type"] == "error":
                dock.observe({"type": "status", "value": event["value"]})
            elif event["type"] in ("segment", "partial", "status"):
                if event["type"] != "status" or not event["value"].startswith("正在连接"):
                    dock.observe(event)
            sent_finished |= event.get("type") == "finished"
            if sent_finished and isinstance(event.get("value"), str):
                filename = event["value"]
                if RECORD_NAME.fullmatch(filename):
                    event["download"] = "/api/records/" + quote(filename)
            await socket.send_json(event)
    if not sent_finished and not socket.closed:
        message = "字幕进程已退出，请重新开始。"
        dock.observe({"type": "status", "value": message})
        await socket.send_json({"type": "error", "value": message})


async def forward_input(socket, process, source):
    async for message in socket:
        if message.type == WSMsgType.TEXT:
            if message.data == "stop":
                break
        elif message.type == WSMsgType.BINARY and source == "tab":
            if len(message.data) == PACKET_BYTES:
                process.stdin.write(frame(AUDIO, message.data))
                await asyncio.wait_for(process.stdin.drain(), 2)


async def run_worker(socket, settings, engine, records, script, phones, dock):
    source = settings["source"]
    mode = settings.get("mode", "voice")
    args = [source, "--engine", str(engine), "--records", str(records)]
    if mode != "voice":
        args.extend(("--mode", mode))
    if mode == "voice" and settings.get("quietOriginal") is True:
        args.append("--quiet-original")
    python = console_python()
    process = await asyncio.create_subprocess_exec(
        str(python), "-u", str(script), *args,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, cwd=HERE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    outgoing = asyncio.create_task(relay_output(process, socket, phones, dock, mode))
    incoming = asyncio.create_task(forward_input(socket, process, source))
    try:
        done, _ = await asyncio.wait((outgoing, incoming), return_when=asyncio.FIRST_COMPLETED)
        if outgoing in done:
            await outgoing
        else:
            await incoming
            if process.returncode is None:
                process.stdin.write(frame(CONTROL))
                await asyncio.wait_for(process.stdin.drain(), 2)
            await asyncio.wait_for(outgoing, 21)
    except (ConnectionResetError, BrokenPipeError):
        pass
    except (TimeoutError, ValueError, OSError):
        if not socket.closed:
            with contextlib.suppress(ConnectionResetError):
                await socket.send_json({"type": "error", "value": "同传进程无响应，已断开连接。"})
    finally:
        if process.stdin:
            process.stdin.close()  # EOF also tells the worker to finish.
        for task in (outgoing, incoming):
            task.cancel()
        await asyncio.gather(outgoing, incoming, return_exceptions=True)
        try:
            # Drain pending output as well, so a closed tab cannot block exit.
            await asyncio.wait_for(process.communicate(), 4)
        except TimeoutError:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.wait()


def create_app(port, *, engine=ENGINE_HOME, records=RECORDS, worker_script=HERE / "worker.py", phones=None):
    authorities = {f"127.0.0.1:{port}", f"localhost:{port}"}
    session = asyncio.Lock()
    phones = PhoneRelay() if phones is None else phones
    dock = CaptionDock(HERE / "caption_dock.py")

    @web.middleware
    async def local_only(request, handler):
        if request.host not in authorities or request.headers.get("Sec-Fetch-Site") == "cross-site":
            raise web.HTTPForbidden()
        response = await handler(request)
        if not response.prepared:
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                f"connect-src 'self' ws://127.0.0.1:{port} ws://localhost:{port}"
            )
        return response

    async def index(_request):
        return web.FileResponse(STATIC / "index.html")

    async def status(_request):
        zoom = any((process.info["name"] or "").casefold() == "zoom.exe"
                   for process in psutil.process_iter(("name",), ad_value=None))
        return web.json_response({
            "service": SERVICE_ID,
            "zoom": zoom,
            "ready": (engine / "interpreter.py").is_file() and (
                (APP_DATA / "volcengine-key.dpapi").is_file() or bool(os.getenv("DOUBAO_SPEECH_API_KEY"))
            ),
            "englishReady": english_available(),
            "busy": session.locked(),
        })

    async def dock_status(_request):
        return web.json_response({"open": dock.is_open, "supported": dock.supported})

    async def dock_control(request):
        if request.headers.get("Origin") != f"http://{request.host}":
            raise web.HTTPForbidden()
        try:
            settings = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(settings, dict):
            raise web.HTTPBadRequest()
        action = settings.get("action")
        language = settings.get("language", "both")
        scale = settings.get("scale", 100)
        if (action not in ("open", "update", "close") or language not in ("both", "en", "zh")
                or type(scale) is not int or not 80 <= scale <= 150):
            raise web.HTTPBadRequest()
        try:
            await dock.configure(action, {"type": "settings", "language": language, "scale": scale})
        except OSError as error:
            message = str(error) if error.errno is None else "无法打开底部字幕条。"
            return web.json_response({"error": message}, status=400)
        return await dock_status(request)

    async def phone_status(_request):
        return web.json_response(phones.status())

    async def phone_toggle(request):
        if request.headers.get("Origin") != f"http://{request.host}":
            raise web.HTTPForbidden()
        try:
            settings = await request.json()
            enabled = settings.get("enabled") if isinstance(settings, dict) else None
            if not isinstance(enabled, bool):
                raise web.HTTPBadRequest()
            await phones.toggle(enabled)
        except (ValueError, OSError) as error:
            message = str(error) if isinstance(error, OSError) and error.errno is None else (
                "无法开启手机连接，请确认电脑已连接 Wi-Fi，且端口 8777 可用。"
            )
            return web.json_response({"error": message}, status=400)
        return web.json_response(phones.status())

    async def phone_qr(_request):
        if not phones.status()["enabled"]:
            raise web.HTTPNotFound()
        return web.Response(body=phones.qr(), content_type="image/svg+xml")

    async def close_receivers(_app):
        await asyncio.gather(phones.toggle(False), dock.configure("close", {}))

    async def history(_request):
        files = []
        for path in records.glob("法律课同传_*.csv"):
            if not RECORD_NAME.fullmatch(path.name) or path.is_symlink():
                continue
            try:
                files.append(record_metadata(path, path.stat()))
            except FileNotFoundError:
                continue
        return web.json_response(sorted(files, key=lambda item: item["modified"], reverse=True))

    async def download(request):
        name = request.match_info["name"]
        path = records / name
        if not RECORD_NAME.fullmatch(name) or path.is_symlink() or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name),
            "Content-Type": "text/csv; charset=utf-8",
        })

    async def live(request):
        if request.headers.get("Origin") != f"http://{request.host}":
            raise web.HTTPForbidden()
        socket = web.WebSocketResponse(heartbeat=15, max_msg_size=16_384)
        await socket.prepare(request)
        try:
            first = await asyncio.wait_for(socket.receive(), 10)
            if first.type != WSMsgType.TEXT:
                return socket
            settings = json.loads(first.data)
            if (not isinstance(settings, dict) or settings.get("source") not in ("zoom", "tab", "sample")
                    or settings.get("mode", "voice") not in ("voice", "bilingual", "english")):
                await socket.send_json({"type": "error", "value": "请选择有效的音源与输出方式。"})
            elif session.locked():
                await socket.send_json({"type": "error", "value": "已有网页同传在运行，请先停止那一场。"})
            else:
                async with session:
                    phones.begin(settings["source"], settings.get("mode", "voice"))
                    dock.observe({"type": "clear"})
                    dock.observe({"type": "status", "value": "正在连接字幕服务"})
                    try:
                        await run_worker(socket, settings, engine, records, worker_script, phones, dock)
                    finally:
                        phones.end()
        except (TimeoutError, ValueError, ConnectionResetError, OSError):
            if not socket.closed:
                with contextlib.suppress(ConnectionResetError):
                    await socket.send_json({"type": "error", "value": "无法启动本机同传，请重试。"})
        finally:
            await socket.close()
        return socket

    app = web.Application(middlewares=[local_only])
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/caption-dock", dock_status)
    app.router.add_post("/api/caption-dock", dock_control)
    app.router.add_get("/api/mobile", phone_status)
    app.router.add_post("/api/mobile", phone_toggle)
    app.router.add_get("/api/mobile/qr", phone_qr)
    app.on_cleanup.append(close_receivers)
    app.router.add_get("/api/records", history)
    app.router.add_get("/api/records/{name}", download)
    app.router.add_get("/live", live)
    app.router.add_static("/assets", STATIC)
    return app


def already_running(url):
    try:
        with urlopen(url + "api/status", timeout=1) as response:
            return json.load(response).get("service") == SERVICE_ID
    except (OSError, ValueError):
        return False


async def serve(port, open_browser):
    url = f"http://127.0.0.1:{port}/"
    if already_running(url):
        if open_browser:
            await asyncio.to_thread(webbrowser.open, url)
        return
    runner = web.AppRunner(create_app(port), access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        if open_browser:
            await asyncio.to_thread(webbrowser.open, url)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8776)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    APP_DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=APP_DATA / "web-launch.log", encoding="utf-8", level=logging.WARNING)
    try:
        asyncio.run(serve(args.port, args.open))
    except KeyboardInterrupt:
        pass
    except OSError:
        LOGGER.exception("Local workspace could not start on port %s", args.port)
        raise
