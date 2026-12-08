"""Windows Zoom audio, streaming Doubao interpretation, and local subtitles."""

import asyncio
import csv
import os
import sys
import subprocess
import time
import uuid
import wave
from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Lock

import numpy as np
import psutil
import pywintypes
import sounddevice as sd
import soxr
import win32crypt
import winaudio
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "vendor"))
from doppelvoice.engine.protocol import EventType, STATUS_SUCCESS, ast_pb

ENDPOINT = "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
RESOURCE = "volc.service_type.10053"
APP_DATA = Path(os.environ["LOCALAPPDATA"]) / "LPABLiveInterpreter"
RECORDS = Path.home() / "Documents" / "法律课同传" / "字幕记录"
KEY_FILE = APP_DATA / "volcengine-key.dpapi"
DEMO_FILE = ROOT / "english-demo.wav"
RATE = 16_000
PACKET_SECONDS = 0.08
PACKET_FRAMES = int(RATE * PACKET_SECONDS)
PACKET_BYTES = PACKET_FRAMES * 2
GLOSSARY = {
    "burden of proof": "举证责任",
    "standard of proof": "证明标准",
    "beyond reasonable doubt": "排除合理怀疑",
    "balance of probabilities": "优势盖然性标准",
    "actus reus": "犯罪客观要件",
    "mens rea": "犯罪主观要件",
    "element of the offence": "犯罪构成要件",
    "causation": "因果关系",
    "the prosecution": "控方",
    "the accused": "被告人",
    "the appellant": "上诉人",
    "indictable offence": "可公诉罪行",
    "summary offence": "即决罪行",
    "self-defence": "正当防卫",
    "Crimes Act 1900 (NSW)": "Crimes Act 1900 (NSW)",
    "Evidence Act 1995 (NSW)": "Evidence Act 1995 (NSW)",
    "R v Tang": "R v Tang",
}
HOT_WORDS = ("LPAB", "New South Wales", "actus reus", "mens rea",
             "Crimes Act 1900", "Evidence Act 1995", "R v Tang")


class InterpreterError(RuntimeError):
    pass


def get_key():
    if KEY_FILE.is_file():
        try:
            return win32crypt.CryptUnprotectData(KEY_FILE.read_bytes(), None, None, None, 1)[1].decode()
        except (OSError, pywintypes.error, UnicodeError):
            raise InterpreterError("无法读取已保存的 API Key，请在本机重新录入。") from None
    return os.getenv("DOUBAO_SPEECH_API_KEY", "").strip()


def save_key(key):
    if not key or not key.isascii() or any(char.isspace() for char in key):
        raise ValueError("请输入火山引擎豆包语音控制台生成的完整 API Key。")
    try:
        encrypted = win32crypt.CryptProtectData(key.encode(), "法律课语音同传", None, None, None, 1)
    except pywintypes.error:
        raise InterpreterError("Windows 无法加密保存 API Key。") from None
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    pending = KEY_FILE.with_name(f"{KEY_FILE.name}.{uuid.uuid4().hex}.tmp")
    pending.write_bytes(encrypted)
    pending.replace(KEY_FILE)


def zoom_process():
    candidates = []
    for process in psutil.process_iter(("pid", "name", "ppid", "create_time"), ad_value=None):
        info = process.info
        if (info["name"] or "").casefold() == "zoom.exe":
            candidates.append(info)
    pids = {info["pid"] for info in candidates}
    roots = [info for info in candidates if info["ppid"] not in pids]
    if not roots:
        raise InterpreterError("请先打开 Zoom 并加入课程。")
    return min(roots, key=lambda info: info["create_time"] or 0)["pid"]


def output_devices():
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    wasapi = next((item for item in hostapis if item["name"] == "Windows WASAPI"), None)
    eligible = wasapi["devices"] if wasapi else range(len(devices))
    return {
        index: devices[index]["name"]
        for index in eligible if devices[index]["max_output_channels"] > 0
    }


class ZoomAudio:
    """Capture only the selected Zoom process tree as 16 kHz mono PCM."""

    def __init__(self, pid, quiet_original=False):
        self.pid = pid
        self.quiet_original = quiet_original
        self.buffer = bytearray()
        self.volume_worker = None

    def __enter__(self):
        self.capture = winaudio.Capture(pid=self.pid, sample_rate=RATE, channels=1)
        if self.quiet_original:
            try:
                self.volume_worker = subprocess.Popen(
                    [str(ROOT / ".venv" / "Scripts" / "python.exe"),
                     str(ROOT / "zoom_volume.py"), str(self.pid)],
                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except OSError:
                pass
        return self

    def __exit__(self, *_exc):
        try:
            self.capture.stop()
        finally:
            if self.volume_worker:
                self.volume_worker.stdin.close()
                try:
                    self.volume_worker.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self.volume_worker.kill()
                    self.volume_worker.wait()

    def read(self):
        for _ in range(20):
            if len(self.buffer) >= PACKET_BYTES * 4:
                break
            chunk = self.capture.read_frame(timeout_ms=0)
            if not chunk:
                break
            self.buffer.extend(chunk)
        packet = bytes(self.buffer[:PACKET_BYTES])
        del self.buffer[:PACKET_BYTES]
        return packet.ljust(PACKET_BYTES, b"\0")


class SampleAudio:
    def __enter__(self):
        if not DEMO_FILE.is_file():
            raise InterpreterError("请先运行 scripts/New-DemoAudio.ps1 生成示例音频。")
        self.wave = wave.open(str(DEMO_FILE), "rb")
        if (self.wave.getframerate(), self.wave.getsampwidth(), self.wave.getnchannels()) != (RATE, 2, 1):
            self.wave.close()
            raise InterpreterError("内置示例音频格式不正确。")
        return self

    def __exit__(self, *_exc):
        self.wave.close()

    def read(self):
        packet = self.wave.readframes(PACKET_FRAMES)
        return packet.ljust(PACKET_BYTES, b"\0") if packet else b""


class AudioOutput:
    def __init__(self, device, volume):
        info = sd.query_devices(device, "output")
        self.rate = int(info["default_samplerate"])
        self.resampler = soxr.ResampleStream(RATE, self.rate, 1, dtype="float32")
        self.buffers = deque()
        self.queued = 0
        self.lock = Lock()
        self.volume = volume
        self.stream = sd.OutputStream(
            samplerate=self.rate, dtype="float32", channels=1, device=device,
            latency="low", callback=self.render,
        )

    def start(self):
        try:
            self.stream.start()
        except sd.PortAudioError:
            self.stream.close()
            raise

    def close(self):
        self.stream.close()

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.close()

    def discard(self):
        self.resampler = soxr.ResampleStream(RATE, self.rate, 1, dtype="float32")
        with self.lock:
            self.buffers.clear()
            self.queued = 0

    def append(self, pcm):
        if len(pcm) % 2:
            raise InterpreterError("收到不完整的 PCM 音频块。")
        source = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        samples = self.resampler.resample_chunk(source)
        if not len(samples):
            return
        with self.lock:
            self.buffers.append(samples)
            self.queued += len(samples)
            while self.queued > self.rate * 8 and len(self.buffers) > 1:
                self.queued -= len(self.buffers.popleft())

    def end_audio(self):
        tail = self.resampler.resample_chunk(np.empty(0, dtype="float32"), last=True)
        if len(tail):
            with self.lock:
                self.buffers.append(tail)
                self.queued += len(tail)

    def render(self, outdata, frames, _timing, _status):
        outdata.fill(0)
        position = 0
        with self.lock:
            while position < frames and self.buffers:
                chunk = self.buffers[0]
                size = min(len(chunk), frames - position)
                outdata[position:position + size, 0] = chunk[:size]
                if size < len(chunk):
                    self.buffers[0] = chunk[size:]
                else:
                    self.buffers.popleft()
                self.queued -= size
                position += size
        outdata *= self.volume()


class SubtitleHistory:
    def __init__(self, folder):
        self.folder = folder
        self.path = None
        self.file = None
        self.writer = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.file:
            self.file.close()

    def add(self, language, start, end, text):
        if self.file is None:
            self.folder.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            self.path = self.folder / f"法律课同传_{stamp}.csv"
            self.file = self.path.open("x", encoding="utf-8-sig", newline="")
            self.writer = csv.writer(self.file)
            self.writer.writerow(("开始秒", "结束秒", "语言", "字幕"))
        # Spreadsheet apps should interpret source transcript content as text.
        cell = "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
        self.writer.writerow((f"{start / 1000:.3f}", f"{end / 1000:.3f}", language, cell))
        self.file.flush()


def request(event, session_id):
    message = ast_pb.TranslateRequest(event=event)
    message.request_meta.SessionID = session_id
    return message


def pcm_format(audio):
    audio.format = "pcm"
    audio.codec = "raw"
    audio.rate = RATE
    audio.bits = 16
    audio.channel = 1


def start_request(session_id, mode="s2s"):
    message = request(EventType.StartSession, session_id)
    message.user.uid = "lpab-interpreter"
    message.user.did = "lpab-interpreter"
    message.denoise = False
    pcm_format(message.source_audio)
    if mode == "s2s":
        pcm_format(message.target_audio)
    params = message.request
    params.mode = mode
    params.source_language = "en"
    params.target_language = "zh"
    params.corpus.glossary_list.update(GLOSSARY)
    params.corpus.hot_words_list.extend(HOT_WORDS)
    return message


def parse_message(raw):
    if not isinstance(raw, bytes):
        raise InterpreterError("同传服务器返回了非二进制消息。")
    event = ast_pb.TranslateResponse.FromString(raw)
    code = event.response_meta.StatusCode
    if code not in (0, STATUS_SUCCESS) or event.event in (EventType.SessionFailed, EventType.SessionCanceled):
        raise InterpreterError(f"同传服务拒绝了请求，状态码 {code}。请检查同传权限、额度和模型配置。")
    return event


def update_subtitle(previous, incoming):
    if not incoming or previous.endswith(incoming):
        return previous
    if incoming.startswith(previous):
        return incoming
    return previous + incoming


async def receive_events(ws, player, history, offset_ms, notify):
    partial = {"en": "", "zh": ""}
    responses = {EventType.SourceSubtitleResponse: "en", EventType.TranslationSubtitleResponse: "zh"}
    starts = {EventType.SourceSubtitleStart: "en", EventType.TranslationSubtitleStart: "zh"}
    ends = {EventType.SourceSubtitleEnd: "en", EventType.TranslationSubtitleEnd: "zh"}
    async for raw in ws:
        message = parse_message(raw)
        event = message.event
        if event == EventType.SessionFinished:
            return
        if player is not None and event == EventType.TTSResponse and message.data:
            if message.data.startswith(b"OggS"):
                raise InterpreterError("服务返回了 Ogg 音频。当前会话要求 16 kHz PCM。")
            player.append(message.data)
        if event in starts:
            language = starts[event]
            partial[language] = message.text
        if event in responses:
            language = responses[event]
            partial[language] = update_subtitle(partial[language], message.text)
            notify("partial", (language, partial[language]))
        if event in ends:
            language = ends[event]
            text = (message.text or partial[language]).strip()
            partial[language] = ""
            notify("partial", (language, ""))
            if text:
                begin = offset_ms + max(0, message.start_time)
                end = offset_ms + max(message.start_time, message.end_time, 0)
                if history is not None:
                    history.add(language, begin, end, text)
                notify("final", (language, text))
                notify("segment", {"language": language, "text": text, "start": begin, "end": end})
        if event == EventType.UsageResponse:
            values = {item.Unit: item.Quantity for item in message.response_meta.Billing.Items}
            if values:
                notify("usage", values)
    raise ConnectionError("同传连接已中断。")


async def send_audio(ws, session_id, audio, stop, notify):
    message = request(EventType.TaskRequest, session_id)
    pcm_format(message.source_audio)
    deadline = time.monotonic()
    total = 0
    peak = 0
    while not stop.is_set():
        packet = audio.read()
        if not packet:
            break
        peak = max(peak, int(np.abs(np.frombuffer(packet, dtype="<i2").astype("int32")).max()))
        message.source_audio.binary_data = packet
        await ws.send(message.SerializeToString())
        total += 1
        if total % 5 == 0:
            notify("peak", peak)
            peak = 0
        deadline = max(deadline + PACKET_SECONDS, time.monotonic())
        await asyncio.sleep(max(0, deadline - time.monotonic()))
    await ws.send(request(EventType.FinishSession, session_id).SerializeToString())


async def run_session(key, source, output, history, offset_ms, stop, notify):
    session_id = uuid.uuid4().hex
    headers = {"X-Api-Key": key, "X-Api-Resource-Id": RESOURCE}
    async with connect(ENDPOINT, additional_headers=headers, proxy=None, open_timeout=8,
                       close_timeout=2, ping_interval=15, max_size=2**20) as ws:
        mode = "s2t" if output is None else "s2s"
        await ws.send(start_request(session_id, mode).SerializeToString())
        first = parse_message(await asyncio.wait_for(ws.recv(), 8))
        if first.event != EventType.SessionStarted:
            raise InterpreterError(f"服务未确认会话，返回事件 {first.event}。")
        if stop.is_set():
            await ws.send(request(EventType.FinishSession, session_id).SerializeToString())
            return
        with source:
            notify("status", "实时字幕进行中" if output is None else "同传进行中")
            notify("ready", True)
            subtitle_offset = getattr(source, 'timestamp_offset_ms', offset_ms)
            tasks = (
                asyncio.create_task(send_audio(ws, session_id, source, stop, notify)),
                asyncio.create_task(receive_events(ws, output, history, subtitle_offset, notify)),
            )
            sender, receiver = tasks
            try:
                done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if sender in done:
                    await sender
                    await asyncio.wait_for(receiver, 5)
                else:
                    await receiver
                    raise ConnectionError("服务端结束了同传会话。")
                if output is not None:
                    output.end_audio()
                    limit = time.monotonic() + 6
                    while output.queued and time.monotonic() < limit:
                        await asyncio.sleep(0.05)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


def interpret(key, output, sample, stop, notify, quiet_original=False, *,
              source_factory=None, records=None):
    history = SubtitleHistory(RECORDS if records is None else records)
    started = time.monotonic()
    service = "豆包实时字幕" if output is None else "豆包同声传译"
    try:
        with history:
            for attempt in range(3):
                if stop.is_set():
                    break
                notify("status", f"正在连接{service}…" if not attempt else f"正在重连（{attempt}/2）…")
                try:
                    if source_factory is not None:
                        source = source_factory()
                    else:
                        source = SampleAudio() if sample else ZoomAudio(zoom_process(), quiet_original)
                    offset_ms = int((time.monotonic() - started) * 1000) if attempt else 0
                    asyncio.run(run_session(key, source, output, None if sample else history,
                                            offset_ms, stop, notify))
                    break
                except InvalidStatus as error:
                    code = error.response.status_code
                    raise InterpreterError(f"火山引擎返回 HTTP {code}。请检查 API Key 和同传服务权限。") from None
                except (ConnectionClosed, ConnectionError, TimeoutError, OSError):
                    if stop.is_set():
                        break
                    if sample or attempt == 2:
                        raise InterpreterError("同传连接失败或超时。请检查网络和火山引擎服务。") from None
                    if output is not None:
                        output.discard()
                    for language in ("en", "zh"):
                        notify("partial", (language, ""))
                    stop.wait(attempt + 1)
        ended = "字幕已停止" if output is None else "同传已停止"
        notify("status", "试听结束" if sample else ended)
    except (InterpreterError, sd.PortAudioError) as error:
        notify("error", str(error).replace(key, "[已隐藏]"))
    except Exception as error:
        notify("error", f"同传程序异常（{type(error).__name__}）。")
    finally:
        notify("finished", history.path)
