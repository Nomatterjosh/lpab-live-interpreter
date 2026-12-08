import asyncio
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import font, messagebox, simpledialog, ttk
from webbrowser import open as open_page

import numpy as np
import sounddevice as sd

from caption_dock_host import CaptionDock
from classroom import ClassroomLesson, microphone_choices, timecode
from english_asr import MODEL_HOME, available as english_available, transcribe
from review_panel import ReviewPanel
from interpreter import (
    AudioOutput, InterpreterError, RECORDS, SampleAudio, ZoomAudio,
    get_key, interpret, output_devices, save_key, zoom_process,
)

ROOT = Path(__file__).resolve().parent
CONSOLE = "https://console.volcengine.com/speech/app"
FONT = "Microsoft YaHei UI"
CLASSROOM_RECORDS = RECORDS.parent / "线下课堂记录"
ZOOM = "桌面 Zoom"
MICROPHONE = "线下课堂 · 麦克风"
LANGUAGES = (("both", "中英双语"), ("zh", "仅中文"), ("en", "仅英文"))


class DockController:
    """Keep window operations off both the audio thread and the Tk event loop."""

    def __init__(self, emit):
        self.emit = emit
        self.loop = asyncio.new_event_loop()
        self.window = CaptionDock(ROOT / "caption_dock.py")
        threading.Thread(target=self.run, name="caption-dock", daemon=True).start()

    def run(self):
        try:
            self.loop.run_forever()
        finally:
            self.loop.close()

    def observe(self, kind, value=None):
        self.loop.call_soon_threadsafe(self.window.observe, {"type": kind, "value": value})

    def configure(self, action, **settings):
        asyncio.run_coroutine_threadsafe(self.apply(action, settings), self.loop)

    async def apply(self, action, settings):
        try:
            await self.window.configure(action, {"type": "settings", **settings})
        except (OSError, RuntimeError) as error:
            detail = str(error) if isinstance(error, OSError) and error.errno is None else ""
            self.emit("dock-error", detail or "无法操作底部字幕条。")
        if action != "update":
            self.report()

    def poll(self):
        self.loop.call_soon_threadsafe(self.report)

    def report(self):
        self.emit("dock-state", self.window.is_open)

    def shutdown(self):
        asyncio.run_coroutine_threadsafe(self.close(), self.loop)

    async def close(self):
        try:
            await self.window.configure("close", {})
        finally:
            self.emit("dock-closed", None)
            self.loop.call_soon(self.loop.stop)


class Application:
    def __init__(self, root):
        self.root = root
        self.events = queue.SimpleQueue()
        self.stop_event = threading.Event()
        self.worker = None
        self.active_mode = None
        self.lesson = None
        self.last_class_folder = None
        self.class_source = tk.StringVar(value=ZOOM)
        self.class_clock = tk.StringVar(value="等待录音")
        self.class_message = tk.StringVar()
        self.closing = False
        self.dock_open = False
        self.dock_pending = False
        self.dock = DockController(self.emit)
        self.volume = 0.75
        self.status = tk.StringVar(value="准备就绪")
        self.connection_status = tk.StringVar()
        self.hint = tk.StringVar()
        self.input_level = tk.DoubleVar(value=0)
        self.quiet_original = tk.BooleanVar(value=True)
        self.output_mode = tk.StringVar(value="voice")
        self.language = tk.StringVar(value="both")
        self.caption_scale = 100
        self.scale_label = tk.StringVar(value="100%")
        self.usage = tk.StringVar()
        self.record_status = tk.StringVar(value="课堂字幕自动保存")
        self.partials = {code: tk.StringVar() for code in ("en", "zh")}
        self.panes = {}
        self.panels = {}
        self.subtitle_font = font.Font(root=root, family=FONT, size=11)
        root.title("法律课同传 · 桌面版")
        root.geometry("960x630")
        root.minsize(840, 520)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.review = ReviewPanel(root, MODEL_HOME / "lecture-e5",
                                  self.language.get, self.review_position, self.jump_to_caption)
        self.build()
        self.refresh_view()
        self.root.after(80, self.drain_events)
        self.dock_poll_timer = self.root.after(500, self.poll_dock)

    def build(self):
        theme = ttk.Style(self.root)
        theme.configure("Title.TLabel", font=(FONT, 18, "bold"))
        theme.configure("Meta.TLabel", foreground="#46566b", font=(FONT, 9))
        view = ttk.Frame(self.root, padding=(22, 16, 22, 15))
        view.pack(fill="both", expand=True)
        view.columnconfigure(0, weight=1)
        view.rowconfigure(6, weight=1)

        top = ttk.Frame(view)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="法律课同传", style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="打开火山控制台", command=lambda: open_page(CONSOLE)).pack(side="right")
        self.key_button = ttk.Button(top, text="API Key", command=self.configure_key)
        self.key_button.pack(side="right", padx=6)
        ttk.Label(view, textvariable=self.hint, style="Meta.TLabel").grid(
            row=1, column=0, sticky="w", pady=(5, 10),
        )

        modes = ttk.Frame(view)
        modes.grid(row=2, column=0, sticky="ew", pady=(0, 9))
        ttk.Label(modes, text="音源").pack(side="left", padx=(0, 8))
        self.source_choice = ttk.Combobox(modes, state="readonly", textvariable=self.class_source,
                                         values=(ZOOM, MICROPHONE), width=20)
        self.source_choice.pack(side="left", padx=(0, 16))
        self.source_choice.bind("<<ComboboxSelected>>", self.change_source)
        ttk.Label(modes, text="输出模式").pack(side="left", padx=(0, 8))
        self.mode_choices = []
        for value, label in (("voice", "语音同传"), ("captions", "仅字幕")):
            option = ttk.Radiobutton(modes, text=label, variable=self.output_mode, value=value,
                                     command=self.refresh_view)
            option.pack(side="left", padx=(0, 14))
            self.mode_choices.append(option)
        ttk.Label(modes, textvariable=self.connection_status, style="Meta.TLabel").pack(side="right")

        settings = ttk.Frame(view)
        settings.grid(row=3, column=0, sticky="ew")
        settings.columnconfigure(0, weight=1)
        self.build_playback_controls(settings)
        self.build_caption_controls(settings)

        self.controls = ttk.Frame(view)
        self.controls.grid(row=4, column=0, sticky="ew", pady=(12, 10))
        self.start_button = ttk.Button(self.controls, text="开始同传", command=lambda: self.start(False))
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(self.controls, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        self.sample_button = ttk.Button(self.controls, text="试听示例", command=lambda: self.start(True))
        self.sample_button.pack(side="left")
        self.check_button = ttk.Button(self.controls, text="检查 Zoom 收音", command=self.check_capture)
        self.check_button.pack(side="left", padx=6)
        ttk.Button(self.controls, text="字幕记录", command=self.open_records).pack(side="right")
        ttk.Button(self.controls, text="课件与总结", command=self.review.open).pack(side="right", padx=8)
        self.quiet_check = ttk.Checkbutton(self.controls, text="同传时降低 Zoom 原声",
                                          variable=self.quiet_original)

        self.build_classroom_controls(view)

        self.pages = ttk.Frame(view)
        self.pages.grid(row=6, column=0, sticky="nsew")
        self.pages.rowconfigure(0, weight=1)
        for code, title in (("en", "英文原文"), ("zh", "中文译文")):
            panel = ttk.LabelFrame(self.pages, text=title, padding=(8, 5))
            panel.columnconfigure(0, weight=1)
            panel.rowconfigure(0, weight=1)
            notes = tk.Text(panel, state="disabled", wrap="word", borderwidth=0, padx=7, pady=5,
                            background="#f6f7fa", foreground="#162237", font=self.subtitle_font)
            notes.tag_configure("time", foreground="#4d6581")
            notes.tag_configure("review-source", background="#dceafb")
            notes.grid(row=0, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(panel, orient="vertical", command=notes.yview)
            scroll.grid(row=0, column=1, sticky="ns")
            notes.configure(yscrollcommand=scroll.set)
            partial = ttk.Label(panel, textvariable=self.partials[code], style="Meta.TLabel")
            partial.grid(row=1, column=0, sticky="ew", pady=(5, 2))
            panel.bind("<Configure>", lambda event, label=partial: label.configure(
                wraplength=max(120, event.width - 44),
            ))
            self.panels[code] = panel
            self.panes[code] = notes

        footer = ttk.Frame(view)
        footer.grid(row=7, column=0, sticky="ew", pady=(10, 0))
        ttk.Label(footer, textvariable=self.status).pack(side="left")
        ttk.Progressbar(footer, maximum=32768, length=75, variable=self.input_level).pack(side="left", padx=10)
        ttk.Label(footer, textvariable=self.usage, style="Meta.TLabel").pack(side="left")
        ttk.Label(footer, textvariable=self.record_status, style="Meta.TLabel").pack(side="right")

    def build_playback_controls(self, view):
        self.playback_controls = ttk.Frame(view)
        self.playback_controls.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(self.playback_controls, text="中文播放设备").pack(side="left")
        self.labels = {}
        try:
            devices = output_devices()
            system_output = sd.default.device[1]
            if system_output >= 0:
                self.labels["Windows 默认播放设备"] = system_output
            self.labels.update((f"{name} [{index}]", index) for index, name in devices.items()
                               if index != system_output)
        except sd.PortAudioError:
            pass
        self.device = ttk.Combobox(self.playback_controls, state="readonly",
                                   values=tuple(self.labels), width=31)
        self.device.pack(side="left", padx=(6, 15))
        if self.labels:
            self.device.current(0)
        ttk.Label(self.playback_controls, text="中文音量").pack(side="left")
        scale = ttk.Scale(self.playback_controls, from_=0, to=100, length=100, command=self.set_volume)
        scale.pack(side="left", padx=(6, 14))
        scale.set(75)

    def build_caption_controls(self, view):
        self.caption_controls = ttk.Frame(view)
        self.caption_controls.grid(row=1, column=0, sticky="ew")
        ttk.Label(self.caption_controls, text="字幕语言").pack(side="left", padx=(0, 12))
        self.language_choices = {}
        for value, label in LANGUAGES:
            option = ttk.Radiobutton(self.caption_controls, text=label, variable=self.language,
                                     value=value, command=self.refresh_view)
            option.pack(side="left", padx=(0, 10))
            self.language_choices[value] = option
        ttk.Label(self.caption_controls, text="字号").pack(side="left", padx=(4, 5))
        self.size_control = ttk.Scale(self.caption_controls, from_=80, to=150, length=90)
        self.size_control.set(100)
        self.size_control.configure(command=self.set_caption_scale)
        self.size_control.pack(side="left")
        ttk.Label(self.caption_controls, textvariable=self.scale_label, width=5).pack(side="left", padx=(5, 12))
        self.dock_button = ttk.Button(self.caption_controls, text="底部字幕条", width=15,
                                     command=self.toggle_dock)
        self.dock_button.pack(side="right")

    def build_classroom_controls(self, view):
        self.class_controls = ttk.LabelFrame(view, text="线下课堂笔记", padding=(10, 7))
        self.class_controls.grid(row=5, column=0, sticky="ew", pady=(0, 9))
        self.class_controls.columnconfigure(2, weight=1)
        ttk.Label(self.class_controls, text="麦克风").grid(row=0, column=0, sticky="w")
        self.microphone = ttk.Combobox(self.class_controls, state="readonly", width=27)
        self.microphone.grid(row=0, column=1, sticky="w", padx=(8, 12))
        ttk.Label(self.class_controls, textvariable=self.class_clock, style="Meta.TLabel").grid(
            row=0, column=2, sticky="w",
        )
        self.class_folder_button = ttk.Button(self.class_controls, text="本课文件", state="disabled",
                                             command=self.open_class_folder)
        self.class_folder_button.grid(row=0, column=3, sticky="e")
        ttk.Label(self.class_controls, text="随手记").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.note_entry = ttk.Entry(self.class_controls, state="disabled")
        self.note_entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 12), pady=(6, 0))
        self.note_entry.bind("<Return>", self.save_class_note)
        self.note_button = ttk.Button(self.class_controls, text="添加笔记", state="disabled",
                                      command=self.save_class_note)
        self.note_button.grid(row=1, column=3, sticky="e", pady=(6, 0))
        ttk.Label(self.class_controls, textvariable=self.class_message, style="Meta.TLabel",
                  wraplength=720).grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))

    def change_source(self, _event=None):
        if self.class_source.get() == MICROPHONE:
            self.output_mode.set("captions")
            self.language.set("en")
            self.mic_options = microphone_choices()
            self.microphone.configure(values=tuple(self.mic_options))
            if self.mic_options:
                self.microphone.current(0)
            self.class_message.set("请先确认课堂允许录音。笔记可按 Enter 保存当前时间点。")
        self.refresh_view()

    def open_class_folder(self):
        if self.last_class_folder:
            os.startfile(self.last_class_folder)

    def save_class_note(self, _event=None):
        lesson = self.lesson
        if lesson is None or not lesson.recording:
            return "break"
        note = self.note_entry.get()
        try:
            if lesson.add_note(note):
                self.note_entry.delete(0, "end")
                self.class_message.set(f"已记下 {timecode(lesson.position_ms)}")
        except OSError:
            self.class_message.set("笔记保存失败，输入内容仍保留在这里。")
        return "break"

    def update_class_clock(self):
        if self.lesson and self.lesson.recording:
            self.class_clock.set("● 录音中  " + timecode(self.lesson.position_ms))

    def selected_mode(self):
        if self.output_mode.get() == "voice":
            return "voice"
        return "english" if self.language.get() == "en" else "bilingual"

    def refresh_view(self):
        mode = self.active_mode or self.selected_mode()
        captions = self.output_mode.get() == "captions"
        in_classroom = self.class_source.get() == MICROPHONE
        if in_classroom:
            self.class_controls.grid()
            self.check_button.pack_forget()
        else:
            self.class_controls.grid_remove()
            self.check_button.pack(side="left", padx=6)
        self.mode_choices[0].configure(state="disabled" if in_classroom or self.worker else "normal")
        if captions:
            self.playback_controls.grid_remove()
            self.quiet_check.pack_forget()
        else:
            self.playback_controls.grid()
            self.quiet_check.pack(side="right", padx=(0, 12))
        self.start_button.configure(text="开始录音" if in_classroom else "开始字幕" if captions else "开始同传")
        self.sample_button.configure(text="查看示例" if captions else "试听示例")
        if in_classroom:
            self.hint.set("麦克风录音保存到本机，英文字幕也在本机离线转写。"
                          if mode == "english" else
                          "麦克风录音保存到本机，生成中文字幕时音频发送给豆包。")
        elif mode == "english":
            self.hint.set("接收桌面 Zoom 原声，在本机转写英文字幕。")
            if self.active_mode == "english":
                self.hint.set("本场正在英文转写。结束后可以改选中文或双语。")
        elif mode == "bilingual":
            self.hint.set("接收桌面 Zoom，老师原声照常播放，豆包生成中英文字幕。")
        else:
            self.hint.set("通过火山引擎翻译 Zoom 原声。字幕语言可随时切换，中文译音继续播放。")
        for language, option in self.language_choices.items():
            option.configure(state="disabled" if self.active_mode == "english" and language != "en" else "normal")
        language = self.language.get()
        visible = ("en", "zh") if language == "both" else (language,)
        for panel in self.panels.values():
            panel.grid_forget()
        for column in range(2):
            self.pages.columnconfigure(column, weight=int(column < len(visible)), uniform="subtitles")
        for column, code in enumerate(visible):
            padding = (0, 5) if column == 0 else (5, 0)
            self.panels[code].grid(row=0, column=column, sticky="nsew",
                                   padx=padding if len(visible) == 2 else 0)
        self.refresh_key_status()
        if not self.closing and self.dock_open:
            self.dock.configure("update", language=language, scale=self.caption_scale)

    def set_volume(self, value):
        self.volume = float(value) / 100

    def set_caption_scale(self, value):
        scale = round(float(value) / 5) * 5
        if scale != self.caption_scale:
            self.caption_scale = scale
            self.scale_label.set(f"{scale}%")
            self.subtitle_font.configure(size=round(11 * scale / 100))
            if self.dock_open:
                self.dock.configure("update", language=self.language.get(), scale=scale)

    def refresh_key_status(self):
        if (self.active_mode or self.selected_mode()) == "english":
            self.connection_status.set("本地英文模型就绪" if english_available() else "本地英文模型未就绪")
        else:
            self.connection_status.set("API Key 已保存" if self.read_key() else "等待火山引擎 API Key")

    @staticmethod
    def read_key():
        try:
            return get_key()
        except (OSError, InterpreterError):
            return ""

    def configure_key(self):
        key = simpledialog.askstring(
            "火山引擎 API Key", "在火山引擎豆包语音控制台开通同声传译后，粘贴 API Key。",
            show="●", parent=self.root,
        )
        if key is None:
            return
        try:
            save_key(key.strip())
        except (ValueError, OSError, InterpreterError) as error:
            messagebox.showerror("无法保存", str(error), parent=self.root)
            return
        self.refresh_key_status()
        self.set_status("密钥已加密保存，可先试示例。")

    def open_records(self):
        RECORDS.mkdir(parents=True, exist_ok=True)
        os.startfile(RECORDS)

    def emit(self, kind, value):
        self.events.put((kind, value))

    def set_status(self, text):
        self.status.set(text)
        self.dock.observe("status", text)

    def toggle_dock(self):
        if self.dock_pending:
            return
        self.dock_pending = True
        self.dock_button.configure(state="disabled")
        self.dock.configure("close" if self.dock_open else "open",
                            language=self.language.get(), scale=self.caption_scale)

    def poll_dock(self):
        self.dock_poll_timer = None
        if self.closing:
            return
        if self.dock_open and not self.dock_pending:
            self.dock.poll()
        self.dock_poll_timer = self.root.after(500, self.poll_dock)

    def set_busy(self, busy):
        for button in (self.start_button, self.sample_button, self.check_button, self.key_button, *self.mode_choices):
            button.configure(state="disabled" if busy else "normal")
        self.stop_button.configure(state="normal" if busy else "disabled")
        self.source_choice.configure(state="disabled" if busy else "readonly")
        self.microphone.configure(state="disabled" if busy else "readonly")
        self.device.configure(state="disabled" if busy else "readonly")
        self.quiet_check.configure(state="disabled" if busy else "normal")
        self.refresh_view()

    def launch_worker(self, target, name):
        self.stop_event.clear()
        self.worker = threading.Thread(target=target, name=name, daemon=True)
        self.set_busy(True)
        self.worker.start()

    def start(self, sample):
        if self.worker or self.closing:
            return
        mode = self.selected_mode()
        if mode == "english" and not english_available():
            self.set_status("本地英文模型未就绪。可先使用中英双语。")
            return
        key = ""
        if mode != "english":
            key = self.read_key()
            if not key:
                self.configure_key()
                key = self.read_key()
                if not key:
                    return
        in_classroom = self.class_source.get() == MICROPHONE and not sample
        device = self.labels.get(self.device.get())
        if in_classroom:
            device = self.mic_options.get(self.microphone.get())
            if device is None:
                self.class_message.set("请先连接麦克风并选择输入设备。")
                return
        if mode == "voice" and device is None:
            messagebox.showerror("请选择声音设备", "请先连接耳机或打开 Windows 的播放设备。", parent=self.root)
            return

        self.active_mode = mode
        self.review.reset()
        self.usage.set("")
        self.record_status.set("示例预览" if sample else "课堂字幕自动保存")
        for code, pane in self.panes.items():
            self.partials[code].set("")
            pane.configure(state="normal")
            pane.delete("1.0", "end")
            for tag in pane.tag_names():
                if tag.startswith("cue-"):
                    pane.tag_delete(tag)
            pane.configure(state="disabled")
        self.dock.observe("clear")
        self.set_status("正在准备字幕…" if mode != "voice" else "正在准备语音同传…")
        if in_classroom:
            self.class_clock.set("正在打开麦克风")
            self.class_message.set("")
            self.note_entry.configure(state="normal")
            self.note_entry.delete(0, "end")
            self.note_entry.configure(state="disabled")
            self.lesson = ClassroomLesson(CLASSROOM_RECORDS, self.stop_event, self.emit)
            files = self.lesson
            language = self.language.get()
            self.launch_worker(lambda: files.run(ROOT, device, mode, language, key), "classroom-recording")
        else:
            quiet_original = mode == "voice" and self.quiet_original.get()
            args = (mode, sample, key, device, quiet_original)
            self.launch_worker(lambda: self.process_session(*args), "lecture-interpreter")

    def process_session(self, mode, sample, key, device, quiet_original):
        record = None

        def notify(kind, value):
            nonlocal record
            if kind == "finished":
                record = value
            elif kind == "status" and mode != "voice" and value == "试听结束":
                self.emit(kind, "示例结束")
            else:
                self.emit(kind, value)

        try:
            if mode == "english":
                def source():
                    return SampleAudio() if sample else ZoomAudio(zoom_process())

                transcribe(source, RECORDS, sample, self.stop_event, notify)
            elif mode == "bilingual":
                interpret(key, None, sample, self.stop_event, notify)
            else:
                with AudioOutput(device, lambda: self.volume) as player:
                    interpret(key, player, sample, self.stop_event, notify, quiet_original)
        except sd.PortAudioError as error:
            self.emit("error", f"无法打开播放设备：{error}")
        except (OSError, RuntimeError, ValueError) as error:
            self.emit("error", f"会话无法启动（{type(error).__name__}）。")
        finally:
            self.emit("finished", record)

    def check_capture(self):
        if self.worker or self.closing:
            return

        def probe():
            peak = 0
            try:
                with ZoomAudio(zoom_process()) as audio:
                    for _ in range(37):
                        if self.stop_event.is_set():
                            break
                        level = int(np.abs(np.frombuffer(audio.read(), dtype="<i2").astype("int32")).max())
                        peak = max(peak, level)
                        self.emit("peak", level)
                        self.stop_event.wait(0.08)
                if self.stop_event.is_set():
                    self.emit("status", "收音检查已停止")
                else:
                    self.emit("status", "已检测到 Zoom 音频" if peak > 20 else "暂未听到 Zoom 声音，请等对方说话后再试")
            except Exception as error:
                self.emit("error", str(error))
            finally:
                self.emit("finished", None)

        self.set_status("正在检查 Zoom 收音…")
        self.launch_worker(probe, "zoom-audio-check")

    def stop(self):
        if self.lesson:
            self.save_class_note()
            self.class_clock.set("正在保存本课")
        self.stop_event.set()
        self.set_status("正在结束并保存…" if self.active_mode else "正在结束收音检查…")
        self.stop_button.configure(state="disabled")

    def close(self):
        if self.closing:
            return
        self.closing = True
        self.review.shutdown()
        if self.dock_poll_timer is not None:
            self.root.after_cancel(self.dock_poll_timer)
            self.dock_poll_timer = None
        if self.worker:
            self.stop()
        else:
            self.dock.shutdown()

    def review_position(self):
        return self.lesson.position_ms if self.lesson is not None else None

    def jump_to_caption(self, language, start):
        pane = self.panes[language]
        ranges = pane.tag_ranges(f"cue-{start}")
        if not ranges:
            return False
        if not self.panels[language].winfo_manager():
            self.language.set(language)
            self.refresh_view()
        pane.tag_remove("review-source", "1.0", "end")
        pane.tag_add("review-source", ranges[0], ranges[1])
        pane.see(ranges[0])
        return True

    def add_segment(self, segment):
        code = segment["language"]
        self.partials[code].set("")
        self.dock.observe("segment", segment)
        self.review.add(segment)
        pane = self.panes[code]
        follow = pane.yview()[1] >= 0.999
        tag = f"cue-{segment['start']}"
        pane.configure(state="normal")
        pane.insert("end", timecode(segment["start"]) + "  ", ("time", tag))
        pane.insert("end", segment["text"] + "\n\n", (tag,))
        if int(pane.index("end-1c").split(".")[0]) > 600:
            pane.delete("1.0", "25.0")
        if follow:
            pane.see("end")
        pane.configure(state="disabled")

    def finish_worker(self):
        if not self.closing:
            self.review.finish()
        self.input_level.set(0)
        self.worker = None
        self.active_mode = None
        if self.closing:
            self.dock.shutdown()
        else:
            self.set_busy(False)

    def drain_events(self):
        self.update_class_clock()
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind in ("status", "error"):
                self.set_status(value)
            elif kind == "peak":
                self.input_level.set(value)
            elif kind == "partial":
                self.partials[value[0]].set(value[1])
                self.dock.observe("partial", value)
            elif kind == "segment":
                self.add_segment(value)
            elif kind == "usage":
                units = {"input_audio_tokens", "output_audio_tokens", "output_text_tokens"}
                total = sum(count for name, count in value.items() if name in units)
                if total:
                    self.usage.set(f"最近计量 {total:,.0f} tokens")
            elif kind == "class-live":
                self.last_class_folder = value
                self.class_folder_button.configure(state="normal")
                self.note_entry.configure(state="normal")
                self.note_button.configure(state="normal")
            elif kind == "class-warning":
                self.class_message.set(value)
            elif kind == "class-finished":
                duration = timecode(self.lesson.position_ms)
                if not self.closing:
                    self.review.finish()
                self.lesson = None
                self.note_entry.configure(state="disabled")
                self.note_button.configure(state="disabled")
                self.class_clock.set(f"录音时长  {duration}" if value else "录音未启动")
                if value:
                    self.last_class_folder = value
                    self.class_folder_button.configure(state="normal")
                    self.record_status.set("已保存本课录音与笔记")
                self.set_status("已停止线下课堂")
                self.finish_worker()
            elif kind == "finished":
                if value:
                    self.record_status.set(f"已保存 {value.name}")
                self.finish_worker()
            elif kind == "dock-state":
                opened = value and self.dock_pending
                self.dock_open = value
                self.dock_pending = False
                self.dock_button.configure(state="normal", text="关闭底部字幕条" if value else "底部字幕条")
                if opened and not self.closing:
                    self.dock.configure("update", language=self.language.get(), scale=self.caption_scale)
            elif kind == "dock-error":
                self.status.set(value)
            elif kind == "dock-closed":
                self.root.destroy()
                return
        self.root.after(80, self.drain_events)


if __name__ == "__main__":
    window = tk.Tk()
    Application(window)
    window.mainloop()
