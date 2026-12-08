"""The desktop lecture-review panel and its background worker."""

from collections import deque
import os
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Thread
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from webbrowser import open as open_page

from classroom import timecode
from lecture_review import (
    MATCH_WINDOW_MS, SUMMARY_WINDOW_MS, Caption, Embeddings, SlideIndex,
    clean, read_slides, recent_captions, summarize,
)


class ReviewWorker:
    """Keep PDF/PPTX parsing and model inference away from Tk and audio capture."""

    def __init__(self, model_folder):
        self.folder = model_folder
        self.jobs = SimpleQueue()
        self.results = SimpleQueue()
        self.model = None
        self.index = None
        Thread(target=self.run, name="lecture-review", daemon=True).start()

    def embeddings(self):
        if self.model is None:
            self.model = Embeddings(self.folder)
        return self.model

    def run(self):
        while (job := self.jobs.get()) is not None:
            kind, token, data = job
            try:
                if kind == "import":
                    slides, notices = read_slides(data)
                    if slides:
                        self.index = SlideIndex(slides, self.embeddings())
                    result = (len(slides), len({slide.path for slide in slides}), notices)
                elif kind == "summary":
                    model_warning = ""
                    try:
                        model = self.embeddings()
                    except Exception:
                        model = None
                        model_warning = "本地语义模型未就绪，已按时间段提取原句。"
                    result = (summarize(data, model), model_warning)
                else:
                    result = self.index.match(data) if self.index is not None else None
                self.results.put((kind, token, result, ""))
            except Exception as error:
                self.results.put((kind, token, None, f"处理失败（{type(error).__name__}）。"))


class ReviewPanel:
    def __init__(self, root, folder, language, audio_position, jump):
        self.root = root
        self.folder = folder
        self.language = language
        self.audio_position = audio_position
        self.jump = jump
        self.worker = None
        self.window = None
        self.captions = deque(maxlen=2400)
        self.revision = 0
        self.deck_revision = 0
        self.running = False
        self.latest = 0
        self.last_caption_at = monotonic()
        self.summary_due = 0.0
        self.match_due = 0.0
        self.finished_at = None
        self.summary_job = None
        self.match_job = None
        self.importing = False
        self.pending_summary = False
        self.has_slides = False
        self.match = None
        self.points = ()
        self.summary_notice = ""
        self.deck_notice = tk.StringVar(root, "导入 PDF 或 PowerPoint（.pptx）")
        self.match_notice = tk.StringVar(root, "等待导入课件。")
        self.summary_label = tk.StringVar(root, "等待本节课的字幕…")
        self.timer = root.after(500, self.tick)

    def executor(self):
        if self.worker is None:
            self.worker = ReviewWorker(self.folder)
        return self.worker

    def reset(self):
        self.revision += 1
        self.captions.clear()
        self.running = True
        self.latest = 0
        self.last_caption_at = monotonic()
        self.finished_at = None
        self.summary_due = self.match_due = 0.0
        self.pending_summary = False
        self.points = ()
        self.summary_notice = ""
        self.summary_label.set("等待本节课的字幕…")
        self.set_match(None, "等待本节课的字幕…" if self.has_slides else "等待导入课件。")
        self.render_summary()

    def position(self):
        current = self.audio_position()
        if current is not None:
            return max(self.latest, current)
        if self.finished_at is not None:
            return self.finished_at
        if self.running and self.captions:
            return self.latest + int((monotonic() - self.last_caption_at) * 1000)
        return self.latest

    def add(self, segment):
        caption = Caption(segment["language"], segment["start"], segment["end"], clean(segment["text"]))
        self.captions.append(caption)
        if caption.end >= self.latest:
            self.latest = caption.end
            self.last_caption_at = monotonic()

    def finish(self):
        if self.running:
            self.finished_at = self.position()
            self.running = False
            self.request_summary()

    def shutdown(self):
        self.root.after_cancel(self.timer)
        if self.worker is not None:
            self.worker.jobs.put(None)

    def open(self):
        if self.window is not None:
            self.window.deiconify()
            self.window.lift()
            return
        self.window = window = tk.Toplevel(self.root)
        window.title("法律课同传 · 课件与总结")
        window.geometry("960x590")
        window.minsize(650, 400)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)

        layout = ttk.Frame(window, padding=16)
        layout.pack(fill="both", expand=True)
        toolbar = ttk.Frame(layout)
        toolbar.pack(fill="x", pady=(0, 10))
        self.import_button = ttk.Button(toolbar, text="导入课件…", command=self.import_slides)
        self.import_button.pack(side="left")
        self.import_button.configure(state="disabled" if self.importing else "normal")
        ttk.Button(toolbar, text="立即总结", command=self.request_summary).pack(side="left", padx=8)
        ttk.Label(toolbar, textvariable=self.deck_notice, wraplength=605, justify="left").pack(
            side="left", padx=8, fill="x", expand=True,
        )
        panes = ttk.Panedwindow(layout, orient="horizontal")
        panes.pack(fill="both", expand=True)
        summary = ttk.LabelFrame(panes, text="最近约 10 分钟 · 字幕要点", padding=10)
        slides = ttk.LabelFrame(panes, text="当前匹配的课件页", padding=10)
        panes.add(summary, weight=3)
        panes.add(slides, weight=2)
        ttk.Label(summary, textvariable=self.summary_label, wraplength=450, justify="left").pack(
            fill="x", pady=(0, 8),
        )
        self.summary_text = self.text_box(summary)
        self.summary_text.tag_configure("time", foreground="#154a84", underline=True)
        ttk.Button(summary, text="回到字幕", command=self.show_main).pack(anchor="w", pady=(8, 0))
        match_label = ttk.Label(slides, textvariable=self.match_notice, wraplength=330, justify="left")
        match_label.pack(fill="x", pady=(0, 8))
        slides.bind("<Configure>", lambda event: match_label.configure(wraplength=max(140, event.width - 27)))
        self.slide_text = self.text_box(slides)
        self.open_button = ttk.Button(slides, text="打开对应课件", command=self.open_slide)
        self.open_button.pack(anchor="w", pady=(8, 0))
        self.render_summary()
        self.render_match()

    @staticmethod
    def text_box(parent):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        box = tk.Text(frame, state="disabled", wrap="word", width=25, padx=8, pady=9,
                      background="#f6f7fa", foreground="#162237", relief="flat",
                      font=("Microsoft YaHei UI", 10))
        box.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=box.yview)
        scroll.pack(side="right", fill="y")
        box.configure(yscrollcommand=scroll.set)
        return box

    def show_main(self):
        self.root.deiconify()
        self.root.lift()

    def import_slides(self):
        paths = filedialog.askopenfilenames(
            parent=self.window, title="选择本节课的课件",
            filetypes=[("PDF 或 PowerPoint", "*.pdf *.pptx"), ("PDF", "*.pdf"), ("PowerPoint", "*.pptx")],
        )
        if paths:
            self.import_files(tuple(Path(path).resolve() for path in paths))

    def import_files(self, paths):
        if self.importing or not paths:
            return
        self.importing = True
        self.deck_notice.set("正在读取课件并建立本地索引…")
        if self.window is not None:
            self.import_button.configure(state="disabled")
        self.executor().jobs.put(("import", None, paths))

    def request_summary(self):
        self.pending_summary = True
        self.schedule_summary()

    def schedule_summary(self):
        if self.summary_job is not None:
            return
        self.pending_summary = False
        self.summary_due = monotonic() + 45
        end = self.position()
        cues = recent_captions(self.captions, end, SUMMARY_WINDOW_MS, self.language())
        if not cues:
            self.points = ()
            self.summary_label.set("最近 10 分钟暂无字幕。" if self.captions else "等待本节课的字幕…")
            self.render_summary()
            return
        self.summary_job = (self.revision, end)
        self.summary_label.set("正在从最近的字幕提取要点…")
        self.executor().jobs.put(("summary", self.summary_job, cues))

    def schedule_match(self):
        if self.match_job is not None or self.importing or not self.has_slides:
            return
        self.match_due = monotonic() + 12
        end = self.position()
        cues = recent_captions(self.captions, end, MATCH_WINDOW_MS, "en")
        if not cues:
            self.set_match(None, "等待新的字幕来匹配课件。")
            return
        self.match_job = (self.revision, self.deck_revision)
        self.executor().jobs.put(("match", self.match_job, cues))

    def tick(self):
        if self.worker is not None:
            while True:
                try:
                    result = self.worker.results.get_nowait()
                except Empty:
                    break
                self.receive(*result)
        now = monotonic()
        if self.pending_summary or (self.running and self.captions and now >= self.summary_due):
            self.schedule_summary()
        if self.running and now >= self.match_due:
            self.schedule_match()
        self.timer = self.root.after(500, self.tick)

    def receive(self, kind, token, value, error):
        if kind == "import":
            self.importing = False
            if self.window is not None:
                self.import_button.configure(state="normal")
            if error:
                self.deck_notice.set("课件索引" + error)
                return
            pages, files, notices = value
            if pages:
                self.deck_revision += 1
                self.has_slides = True
                self.deck_notice.set(f"已导入 {files} 份课件 · {pages} 页文字")
                self.set_match(None, "正在查找与当前字幕相关的课件页…")
                self.match_due = 0.0
                self.schedule_match()
            else:
                self.deck_notice.set("此次导入没有可匹配的文字页。")
            if notices and self.window is not None:
                messagebox.showwarning("课件导入", "\n".join(notices), parent=self.window)
        elif kind == "summary":
            self.summary_job = None
            revision, end = token
            if revision != self.revision:
                return
            if error:
                self.summary_label.set("总结" + error)
                return
            self.points, self.summary_notice = value
            start = max(0, end - SUMMARY_WINDOW_MS)
            language = "中文" if self.points and self.points[0].language == "zh" else "英文"
            self.summary_label.set(f"{timecode(start)} – {timecode(end)} · {language}字幕 · 点时间回原文")
            self.render_summary()
        else:
            self.match_job = None
            if token != (self.revision, self.deck_revision):
                self.match_due = 0.0
                if not self.running:
                    self.schedule_match()
                return
            self.set_match(value, "课件匹配" + error if error else "暂未找到足够相关的课件页。")

    def render_summary(self):
        if self.window is None:
            return
        box = self.summary_text
        box.configure(state="normal")
        box.delete("1.0", "end")
        for tag in box.tag_names():
            if tag.startswith("point-"):
                box.tag_delete(tag)
        for index, caption in enumerate(self.points):
            tag = f"point-{index}"
            box.insert("end", timecode(caption.start), ("time", tag))
            box.insert("end", "  " + caption.text + "\n\n")
            box.tag_bind(tag, "<Button-1>", lambda event, cue=caption: self.jump_to(cue))
            box.tag_bind(tag, "<Enter>", lambda event: box.configure(cursor="hand2"))
            box.tag_bind(tag, "<Leave>", lambda event: box.configure(cursor="xterm"))
        if self.summary_notice:
            box.insert("end", self.summary_notice)
        box.configure(state="disabled")

    def jump_to(self, caption):
        if self.jump(caption.language, caption.start):
            self.show_main()
        else:
            messagebox.showinfo("字幕原文", "这段原文已从字幕窗口滚出，可按时间在保存的字幕记录中查看。",
                                parent=self.window)

    def set_match(self, slide, message):
        self.match = slide
        if slide is not None:
            unit = "张" if slide.path.suffix.lower() == ".pptx" else "页"
            message = f"{slide.path.name}\n第 {slide.number} {unit}"
            if slide.title:
                message += f" · {slide.title}"
        self.match_notice.set(message)
        self.render_match()

    def render_match(self):
        if self.window is None:
            return
        box = self.slide_text
        box.configure(state="normal")
        box.delete("1.0", "end")
        if self.match is not None:
            box.insert("end", self.match.text)
        box.configure(state="disabled")
        self.open_button.configure(state="normal" if self.match is not None else "disabled")

    def open_slide(self):
        if self.match is None:
            return
        slide = self.match
        try:
            if not slide.path.is_file():
                raise FileNotFoundError(slide.path.name)
            if slide.path.suffix.lower() == ".pdf":
                if not open_page(f"{slide.path.as_uri()}#page={slide.number}"):
                    os.startfile(slide.path)
            else:
                os.startfile(slide.path)
        except OSError:
            messagebox.showerror("无法打开课件", "请检查原课件是否仍在导入时的位置。", parent=self.window)
