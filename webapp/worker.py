"""Keep native Windows audio and the cloud connection off the HTTP process."""

import argparse
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import sys
from threading import Event, Thread

from pipe_protocol import AUDIO, CONTROL, HEADER, PACKET_BYTES, frame, unpack_header


class BrowserAudio:
    def __init__(self):
        self.packets = Queue(maxsize=25)
        self.silence = bytes(PACKET_BYTES)

    def put(self, packet):
        try:
            self.packets.put_nowait(packet)
        except Full:
            self.read()
            self.packets.put_nowait(packet)

    def __enter__(self):
        # Don't replay previously buffered sound after a provider reconnect.
        while True:
            try:
                self.packets.get_nowait()
            except Empty:
                return self

    def __exit__(self, *_exc):
        pass

    def read(self):
        try:
            return self.packets.get_nowait()
        except Empty:
            return self.silence


def send(kind, payload):
    sys.stdout.buffer.write(frame(kind, payload))
    sys.stdout.buffer.flush()


def notify(kind, value):
    if kind == "final":
        return  # The browser uses the corresponding timestamped segment.
    if isinstance(value, Path):
        value = value.name
    send(CONTROL, json.dumps({"type": kind, "value": value}, ensure_ascii=False).encode())


class BrowserPlayback:
    queued = 0

    def append(self, pcm):
        if len(pcm) % 2:
            raise ValueError("Invalid PCM from provider")
        send(AUDIO, pcm)

    def end_audio(self):
        pass  # Each WebSocket frame already contains playable PCM.

    def discard(self):
        notify("audio-reset", None)


def read_exact(size):
    data = bytearray()
    while len(data) < size:
        part = os.read(sys.stdin.fileno(), size - len(data))
        if not part:
            raise EOFError
        data.extend(part)
    return bytes(data)


def read_commands(stop, source):
    try:
        while not stop.is_set():
            kind, size = unpack_header(read_exact(HEADER.size))
            if kind == CONTROL and size == 0:
                break
            payload = read_exact(size)
            if source and kind == AUDIO and size == PACKET_BYTES:
                source.put(payload)
    except (EOFError, OSError, ValueError):
        pass
    finally:
        stop.set()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=("zoom", "tab", "sample"))
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--quiet-original", action="store_true")
    parser.add_argument("--mode", choices=("voice", "bilingual", "english"), default="voice")
    args = parser.parse_args()
    # stdin comes from an asyncio byte pipe, not a Windows text console.
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    sys.path.insert(0, str(args.engine))
    try:
        import interpreter

        key = interpreter.get_key() if args.mode != "english" else None
    except (ImportError, RuntimeError, OSError) as error:
        notify("error", f"同传引擎未就绪（{type(error).__name__}）。")
        notify("finished", None)
        return
    if args.mode != "english" and not key:
        notify("error", "请先在桌面版同传工具中配置豆包语音 API Key。")
        notify("finished", None)
        return
    browser_source = BrowserAudio() if args.source == "tab" else None
    stop = Event()
    Thread(target=read_commands, args=(stop, browser_source), daemon=True).start()
    sample = args.source == "sample"
    wants_voice = args.mode == "voice"
    if args.mode == "english":
        from english_asr import transcribe

        def source_factory():
            if browser_source is not None:
                return browser_source
            return interpreter.SampleAudio() if sample else interpreter.ZoomAudio(interpreter.zoom_process())

        transcribe(source_factory, args.records, sample, stop, notify)
        return
    interpreter.interpret(
        key, BrowserPlayback() if wants_voice else None, sample, stop, notify,
        quiet_original=wants_voice and args.source == "zoom" and args.quiet_original,
        source_factory=(lambda: browser_source) if browser_source else None,
        records=args.records,
    )


if __name__ == "__main__":
    main()
