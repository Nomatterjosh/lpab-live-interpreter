"""Manage the Windows caption bar without involving the audio worker."""

import asyncio
from collections import deque
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys


def console_python():
    python = Path(sys.executable)
    return python.with_name("python.exe") if python.name.lower() == "pythonw.exe" else python


class CaptionDock:
    def __init__(self, script):
        self.script = script
        self.process = None
        self.ready = False
        self.lock = asyncio.Lock()
        self.recent = deque(maxlen=8)
        self.partials = {}
        self.status = "等待开始"

    @property
    def supported(self):
        return os.name == "nt" and self.script.is_file()

    @property
    def is_open(self):
        return self.ready and self.process is not None and self.process.returncode is None

    def observe(self, event):
        kind = event["type"]
        if kind == "clear":
            self.recent.clear()
            self.partials.clear()
        elif kind == "segment":
            self.recent.append(event)
        elif kind == "partial":
            self.partials[event["value"][0]] = event
        elif kind == "status":
            self.status = event["value"]
        else:
            return
        self.send(event)

    def send(self, event):
        if not self.is_open:
            return
        pipe = self.process.stdin
        # A busy window cannot stall classroom capture or build an unbounded backlog.
        if pipe.is_closing() or pipe.transport.get_write_buffer_size() >= 65536:
            return
        data = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with contextlib.suppress(OSError):
            pipe.write(data + b"\n")

    async def configure(self, action, settings):
        async with self.lock:
            if action == "close":
                await self.close_process()
                return
            if action == "open" and not self.is_open:
                await self.start()
                self.send(settings)
                self.send({"type": "status", "value": self.status})
                for event in self.recent:
                    self.send(event)
                for event in self.partials.values():
                    self.send(event)
            else:
                self.send(settings)

    async def start(self):
        if not self.supported:
            raise OSError("当前设备无法打开 Windows 底部字幕条。")
        process = await asyncio.create_subprocess_exec(
            str(console_python()), "-u", str(self.script),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, cwd=self.script.parent,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.process = process
        self.ready = False
        try:
            response = await asyncio.wait_for(process.stdout.readline(), timeout=5)
            message = json.loads(response)
            if not isinstance(message, dict):
                raise ValueError("invalid caption bar response")
            if message.get("type") != "ready":
                raise OSError(message.get("value") or "Windows 底部字幕条启动失败。")
            self.ready = True
        except (ValueError, TimeoutError) as error:
            await self.close_process()
            raise OSError("Windows 底部字幕条启动失败。") from error
        except (OSError, asyncio.CancelledError):
            await self.close_process()
            raise

    async def close_process(self):
        self.send({"type": "close"})
        process, self.process = self.process, None
        self.ready = False
        if process is None or process.returncode is not None:
            return
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=2)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
