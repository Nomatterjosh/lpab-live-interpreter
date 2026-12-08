"""Opt-in, receive-only Wi-Fi relay for the bundled phone apps."""

import asyncio
import base64
from collections import deque
import contextlib
import hmac
from ipaddress import IPv4Address, IPv4Network, ip_address
import json
from pathlib import Path
import secrets
import socket

from aiohttp import WSMsgType, web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import psutil
import qrcode
from qrcode.image.svg import SvgPathImage
from io import BytesIO

PORT = 8777
LIMIT = 4
PREFIX = b"lpab-mobile-v1/"
PRIVATE = tuple(IPv4Network(name) for name in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
ASSETS = Path(__file__).resolve().parent.parent / "mobile" / "www"


def local_interface():
    preferred = None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        with contextlib.suppress(OSError):
            probe.connect(("192.0.2.1", 9))
            preferred = probe.getsockname()[0]
    candidates = []
    for name, addresses in psutil.net_if_addrs().items():
        if any(part in name.casefold() for part in ("tailscale", "virtual", "vethernet", "vpn")):
            continue
        for address in addresses:
            if address.family != socket.AF_INET or not address.netmask:
                continue
            host = IPv4Address(address.address)
            if any(host in network for network in PRIVATE):
                network = IPv4Network((address.address, address.netmask), strict=False)
                candidates.append((str(host), network))
    if not candidates:
        raise OSError("请先让电脑和手机连接同一个 Wi-Fi，再开启手机连接。")
    return next((candidate for candidate in candidates if candidate[0] == preferred), candidates[0])


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def derive_key(secret, purpose, transcript):
    return hmac.digest(secret, PREFIX + purpose + transcript, "sha256")


class PhoneRelay:
    def __init__(self, *, interface=local_interface, port=PORT):
        self.interface = interface
        self.port = port
        self.runner = None
        self.token = b""
        self.host = ""
        self.network = None
        self.active = False
        self.ready = False
        self.source = None
        self.mode = 'voice'
        self.lines = deque(maxlen=160)
        self.connections = {}
        self.pending = 0
        self.lifecycle = asyncio.Lock()

    @property
    def authority(self):
        return f"{self.host}:{self.port}"

    def status(self):
        if self.runner is None:
            return {"enabled": False}
        code = base64.b32encode(self.token).decode().rstrip("=")
        return {
            "enabled": True, "address": self.authority, "url": f"http://{self.authority}/",
            "code": "-".join(code[index:index + 5] for index in range(0, len(code), 5)),
            "devices": len(self.connections),
        }

    async def toggle(self, enabled):
        async with self.lifecycle:
            if not enabled:
                await self.disable()
                return
            if self.runner is not None:
                return
            host, network = self.interface()
            app = web.Application(middlewares=[self.restrict], client_max_size=4096)
            app.router.add_get("/", self.index)
            app.router.add_get("/phone-stream", self.attach)
            app.router.add_get("/{file:phone\\.js|phone\\.css|manifest\\.webmanifest|icon\\.png|touch\\.png}", self.asset)
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
            await runner.setup()
            self.host, self.network = host, network
            self.token = secrets.token_bytes(12)
            try:
                await web.TCPSite(runner, host, self.port).start()
            except OSError:
                self.token = b""
                await runner.cleanup()
                raise
            self.runner = runner

    async def disable(self):
        self.token = b""
        runner, self.runner = self.runner, None
        sockets = list(self.connections)
        self.lines.clear()
        if sockets:
            await asyncio.gather(*(client.close(code=1001) for client in sockets), return_exceptions=True)
        if runner is not None:
            await runner.cleanup()

    @web.middleware
    async def restrict(self, request, handler):
        try:
            remote = ip_address(request.remote)
        except ValueError:
            raise web.HTTPForbidden() from None
        if not self.token or request.host != self.authority or remote not in self.network:
            raise web.HTTPForbidden()
        response = await handler(request)
        if not response.prepared:
            response.headers.update({
                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": (
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                    f"connect-src ws://{self.authority}; frame-ancestors 'none'; base-uri 'none'"
                ),
            })
        return response

    async def index(self, _request):
        return web.FileResponse(ASSETS / "index.html")

    async def asset(self, request):
        return web.FileResponse(ASSETS / request.match_info["file"])

    def qr(self):
        status = self.status()
        image = qrcode.make(status["url"] + "#code=" + status["code"], image_factory=SvgPathImage)
        buff = BytesIO()
        image.save(buff)
        return buff.getvalue()

    def begin(self, source, mode="voice"):
        self.active, self.ready, self.source, self.mode = True, False, source, mode
        self.lines.clear()
        self.event({"type": "session", "active": True, "source": source, "mode": mode})

    def end(self):
        self.active, self.ready = False, False
        self.event({"type": "session", "active": False})

    def event(self, event):
        kind = event["type"]
        if kind == "ready":
            self.ready = True
        elif kind == "status" and event["value"].startswith("正在重连"):
            self.ready = False
        if not self.token:
            return
        if kind == "segment":
            self.lines.append(event["value"])
        if kind in ("session", "ready", "status", "partial", "segment", "audio-reset", "error"):
            self.broadcast(self.json_frame(event))

    def audio(self, pcm):
        if self.connections:
            self.broadcast(b"\x02" + pcm)

    @staticmethod
    def json_frame(event):
        return b"\x01" + json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()

    def broadcast(self, data):
        for client, queue in tuple(self.connections.items()):
            try:
                queue.put_nowait(data)
            except asyncio.QueueFull:
                # An overloaded phone can reconnect without slowing playback on the computer.
                if not client.closed:
                    self.connections.pop(client, None)
                    asyncio.create_task(client.close(code=1013))

    async def deliver(self, client, queue, key):
        cipher = AESGCM(key)
        for counter in range(1, 2**32):
            message = await queue.get()
            nonce = counter.to_bytes(12, "big")
            await asyncio.wait_for(client.send_bytes(nonce + cipher.encrypt(nonce, message, None)), 3)

    async def attach(self, request):
        allowed_origins = {f"http://{self.authority}", "https://localhost", "http://localhost",
                           "capacitor://localhost", "null"}
        if request.headers.get("Origin") not in allowed_origins or self.pending >= 8:
            raise web.HTTPForbidden()
        client = web.WebSocketResponse(heartbeat=15, max_msg_size=2048)
        await client.prepare(request)
        self.pending += 1
        sender = None
        try:
            challenge = secrets.token_bytes(24)
            await client.send_json({"challenge": encoded(challenge), "version": 1})
            incoming = await asyncio.wait_for(client.receive(), 5)
            if incoming.type != WSMsgType.TEXT:
                return client
            reply = json.loads(incoming.data)
            if not isinstance(reply, dict):
                return client
            nonce = base64.b64decode(reply.get("nonce", ""), validate=True)
            proof = base64.b64decode(reply.get("proof", ""), validate=True)
            if len(nonce) != 24 or not self.token:
                return client
            transcript = challenge + nonce
            if not hmac.compare_digest(proof, derive_key(self.token, b"auth", transcript)):
                await client.close(code=4001, message=b"Pairing code rejected")
                return client
            if len(self.connections) >= LIMIT:
                await client.close(code=4002, message=b"Too many phones")
                return client
            key = derive_key(self.token, b"audio", transcript)
            queue = asyncio.Queue(maxsize=48)
            queue.put_nowait(self.json_frame({
                "type": "snapshot", "active": self.active, "ready": self.ready,
                "source": self.source, "mode": self.mode, "lines": list(self.lines),
            }))
            self.connections[client] = queue
            sender = asyncio.create_task(self.deliver(client, queue, key))
            reader = asyncio.create_task(client.receive())
            try:
                done, _ = await asyncio.wait((sender, reader), return_when=asyncio.FIRST_COMPLETED)
                if sender in done:
                    await sender
            finally:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        except (TimeoutError, ValueError, TypeError, ConnectionError):
            pass
        finally:
            self.pending -= 1
            self.connections.pop(client, None)
            if sender is not None:
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)
            with contextlib.suppress(ConnectionError):
                await client.close()
        return client
