"""Record a microphone locally and feed a separate live subtitle session."""

import csv
from datetime import datetime
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
import wave

import numpy as np
import sounddevice as sd
import soxr

from english_asr import transcribe
from interpreter import PACKET_BYTES, PACKET_SECONDS, RATE, interpret


def microphone_choices():
    try:
        devices = sd.query_devices()
        preferred = sd.default.device[0]
    except sd.PortAudioError:
        return {}
    choices = {}
    if preferred >= 0 and devices[preferred]["max_input_channels"] > 0:
        choices["Windows 默认麦克风"] = preferred
    for index, device in enumerate(devices):
        if index != preferred and device["max_input_channels"] > 0:
            choices[f"{device['name']} [{index}]"] = index
    return choices


def timecode(milliseconds):
    seconds = max(0, int(milliseconds) // 1000)
    minutes, seconds = divmod(seconds, 60)
    return f"{minutes:02}:{seconds:02}"


def to_pcm(samples):
    return np.round(np.clip(samples, -1, 32767 / 32768) * 32768).astype("<i2").tobytes()


class CaptionInput:
    def __init__(self, lesson):
        self.lesson = lesson
        self.queue = Queue(maxsize=32)
        self.lagging = False
        self.timestamp_offset_ms = 0

    def __enter__(self):
        with self.lesson.lock:
            self.timestamp_offset_ms = self.lesson.position_ms
            self.lesson.feed = self
        return self

    def __exit__(self, *_error):
        with self.lesson.lock:
            self.lesson.feed = None

    def read(self):
        if self.lagging:
            raise ConnectionError("Subtitle input fell behind the local recording.")
        try:
            return self.queue.get(timeout=0.3)
        except Empty:
            if self.lesson.stop.is_set():
                return b""
            return bytes(PACKET_BYTES)


class ClassroomLesson:
    def __init__(self, directory, stop, notify):
        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
        self.folder = directory / stamp
        self.audio_path = self.folder / "课堂录音.wav"
        self.notes_path = self.folder / "课堂笔记.md"
        self.stop = stop
        self.notify = notify
        self.started = Event()
        self.lock = Lock()
        self.feed = None
        self.frames = 0
        self.notes = []
        self.subtitles = None

    @property
    def position_ms(self):
        return self.frames * 1000 // RATE

    @property
    def recording(self):
        return self.started.is_set() and not self.stop.is_set()

    def add_note(self, text):
        cleaned = text.strip()
        if not cleaned or not self.started.is_set():
            return False
        with self.lock:
            self.notes.append((self.position_ms, cleaned))
            try:
                self.write_notes()
            except OSError:
                self.notes.pop()
                raise
        return True

    def write_notes(self, excerpts=None):
        date = datetime.strptime(self.folder.name, "%Y-%m-%d_%H-%M-%S-%f")
        rows = [f"# 课堂笔记 · {date:%Y-%m-%d %H:%M}", "", "## 我的笔记", ""]
        rows.extend(f"- [{timecode(at)}] {' '.join(text.splitlines())}" for at, text in self.notes)
        if not self.notes:
            rows.append("本节课没有手记。")
        rows.extend(("", "## 复习时间线", ""))
        if excerpts:
            rows.extend(f"- [{timecode(at)}] {' '.join(text.splitlines())}" for at, text in excerpts)
        elif excerpts is None:
            rows.append("字幕定稿后可在这里查看带时间点的课堂摘录。")
        else:
            rows.append("本次没有可用的定稿字幕。")
        pending = self.notes_path.with_suffix(".md.pending")
        pending.write_text("\n".join(rows) + "\n", encoding="utf-8")
        pending.replace(self.notes_path)

    def extract_subtitles(self, language):
        if not self.subtitles or not self.subtitles.is_file():
            return []
        preferred = "en" if language == "en" else "zh"
        with self.subtitles.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            buckets = {}
            for row in reader:
                if row["语言"] != preferred:
                    continue
                start = round(float(row["开始秒"]) * 1000)
                text = row["字幕"].strip().removeprefix("'")
                if text:
                    buckets.setdefault(start // 180_000, []).append((start, text))
        # Keep excerpts from across each three-minute interval.
        selection = []
        for lines in buckets.values():
            points = sorted({0, len(lines) // 2, len(lines) - 1})
            selection.extend(lines[index] for index in points)
        return selection

    def publish(self, output, packet, *, stream=True):
        output.writeframes(packet)
        with self.lock:
            self.frames += len(packet) // 2
            if stream and self.feed is not None:
                try:
                    self.feed.queue.put_nowait(packet)
                except Full:
                    self.feed.lagging = True

    def capture(self, microphone, rate, output):
        resampler = soxr.ResampleStream(rate, RATE, 1, dtype="float32")
        pending = bytearray()
        warned = False
        packets = 0
        peak = 0
        while not self.stop.is_set():
            samples, overflowed = microphone.read(round(rate * PACKET_SECONDS))
            if overflowed and not warned:
                warned = True
                self.notify("class-warning", "麦克风出现丢帧，录音和字幕正在继续。")
            if len(samples) == 0:
                break
            pending.extend(to_pcm(resampler.resample_chunk(samples[:, 0], last=False)))
            while len(pending) >= PACKET_BYTES:
                packet = bytes(pending[:PACKET_BYTES])
                del pending[:PACKET_BYTES]
                self.publish(output, packet)
                packets += 1
                peak = max(peak, int(np.abs(np.frombuffer(packet, dtype="<i2").astype(np.int32)).max()))
                if packets % 5 == 0:
                    self.notify("peak", peak)
                    peak = 0
        tail = resampler.resample_chunk(np.empty(0, dtype=np.float32), last=True)
        pending.extend(to_pcm(tail))
        if pending:
            self.publish(output, bytes(pending), stream=False)

    def subtitles_worker(self, engine, mode, key):
        problem = None

        def event(kind, value):
            nonlocal problem
            if kind == "finished":
                self.subtitles = value
            elif kind == "peak":
                return
            elif kind == "error":
                problem = value
            else:
                self.notify(kind, value)

        try:
            if mode == "english":
                transcribe(lambda: CaptionInput(self), self.folder, False, self.stop, event)
            else:
                interpret(key, None, False, self.stop, event,
                          source_factory=lambda: CaptionInput(self), records=self.folder)
        except (OSError, RuntimeError, ValueError) as error:
            problem = f"字幕处理出现 {type(error).__name__}。"
        if not self.stop.is_set():
            message = "字幕已暂停，录音和手记仍在保存。"
            self.notify("class-warning", f"{message}{problem or ''}")

    def run(self, engine, device, mode, language, key, input_stream=sd.InputStream):
        subtitle_thread = None
        try:
            rate = int(sd.query_devices(device, "input")["default_samplerate"])
            with input_stream(device=device, channels=1, samplerate=rate, dtype="float32",
                              latency="high") as microphone:
                self.folder.mkdir(parents=True, exist_ok=False)
                self.write_notes()
                with self.audio_path.open("wb") as recording, wave.open(recording, "wb") as output:
                    output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
                    self.started.set()
                    self.notify("class-live", self.folder)
                    subtitle_thread = Thread(target=self.subtitles_worker, args=(engine, mode, key), daemon=True)
                    subtitle_thread.start()
                    self.capture(microphone, rate, output)
        except (sd.PortAudioError, OSError, RuntimeError, ValueError, wave.Error) as error:
            self.notify("class-warning", f"麦克风录音已停止。{error}")
        finally:
            self.stop.set()
            if subtitle_thread is not None:
                subtitle_thread.join()
            if self.started.is_set():
                with self.lock:
                    try:
                        self.write_notes(self.extract_subtitles(language))
                    except (OSError, KeyError, ValueError) as error:
                        self.notify("class-warning", f"无法生成复习时间线。{error}")
            self.notify("class-finished", self.folder if self.audio_path.is_file() else None)
