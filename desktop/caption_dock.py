"""Display local captions in a Windows appbar controlled by a UTF-8 pipe."""

import ctypes
from ctypes import wintypes
import json
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import font

import win32api
import win32con
import win32gui


ABM_NEW = 0
ABM_REMOVE = 1
ABM_QUERYPOS = 2
ABM_SETPOS = 3
ABM_ACTIVATE = 6
ABM_WINDOWPOSCHANGED = 9
ABE_BOTTOM = 3
ABN_POSCHANGED = 1
ABN_FULLSCREENAPP = 2
ABN_WINDOWARRANGE = 3
WM_DPICHANGED = 0x02E0

BACKGROUND = "#101d2e"
FOREGROUND = "#ffffff"
IN_PROGRESS = "#d8e5f0"
PREVIOUS = "#b1c3d4"
ACCENT = "#72dec3"
LANGUAGES = {"both": ("zh", "en"), "zh": ("zh",), "en": ("en",)}


class AppBarData(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uCallbackMessage", wintypes.UINT),
        ("uEdge", wintypes.UINT),
        ("rc", wintypes.RECT),
        ("lParam", wintypes.LPARAM),
    )


shell32 = ctypes.WinDLL("shell32")
shell32.SHAppBarMessage.argtypes = (wintypes.DWORD, ctypes.POINTER(AppBarData))
shell32.SHAppBarMessage.restype = ctypes.c_size_t
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
user32.GetDpiForWindow.restype = wintypes.UINT
PROC_ARGS = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
WINDOW_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *PROC_ARGS)
set_window_proc = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
set_window_proc.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_void_p)
set_window_proc.restype = ctypes.c_void_p
user32.CallWindowProcW.argtypes = (ctypes.c_void_p, *PROC_ARGS)
user32.CallWindowProcW.restype = ctypes.c_ssize_t


class AppBar:
    """Negotiate a non-overlapping work area with Explorer."""

    def __init__(self, hwnd, monitor):
        self.hwnd = hwnd
        self.monitor = monitor
        self.notification = win32gui.RegisterWindowMessage("LPABCaptionAppBar")
        self.taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self.needs_layout = True
        self.needs_registration = False
        self.full_screen = False
        self.arranging = False
        self.z_changed = False
        self.window_changed = False
        self.activated = False
        self.registered = False
        self.last_proposal = None
        self.approved = None
        self.callback = WINDOW_PROC(self._window_proc)
        self.previous_proc = set_window_proc(
            hwnd, win32con.GWL_WNDPROC, ctypes.cast(self.callback, ctypes.c_void_p),
        )
        if not self.previous_proc:
            raise ctypes.WinError(ctypes.get_last_error())

    def _data(self):
        data = AppBarData()
        data.cbSize = ctypes.sizeof(AppBarData)
        data.hWnd = self.hwnd
        data.uEdge = ABE_BOTTOM
        data.uCallbackMessage = self.notification
        return data

    @staticmethod
    def _send(message, data):
        return shell32.SHAppBarMessage(message, ctypes.byref(data))

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == self.notification:
            if wparam == ABN_POSCHANGED:
                self.needs_layout = True
            elif wparam == ABN_FULLSCREENAPP:
                self.full_screen = bool(lparam)
                self.z_changed = True
            elif wparam == ABN_WINDOWARRANGE:
                self.arranging = bool(lparam)
                self.z_changed = True
            return 0
        if message == self.taskbar_created:
            self.needs_registration = True
        elif message in (WM_DPICHANGED, win32con.WM_DISPLAYCHANGE):
            self.needs_layout = True
        elif message == win32con.WM_WINDOWPOSCHANGED:
            self.window_changed = True
        elif message == win32con.WM_ACTIVATE:
            self.activated = True
        return user32.CallWindowProcW(self.previous_proc, hwnd, message, wparam, lparam)

    def register(self):
        if not self._send(ABM_NEW, self._data()):
            raise OSError("Windows 无法预留底部字幕空间。")
        self.registered = True
        self.needs_registration = False
        self.needs_layout = True
        self.last_proposal = None

    def _monitor_bounds(self):
        try:
            return win32api.GetMonitorInfo(self.monitor)["Monitor"]
        except win32api.error:
            self.monitor = win32api.MonitorFromWindow(self.hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            return win32api.GetMonitorInfo(self.monitor)["Monitor"]

    def reserve(self, height):
        self.needs_layout = False
        left, _, right, bottom = self._monitor_bounds()
        data = self._data()
        data.rc = wintypes.RECT(left, bottom - height, right, bottom)
        if not self._send(ABM_QUERYPOS, data):
            raise OSError("Windows 无法计算底部字幕位置。")
        data.rc.top = data.rc.bottom - height
        proposal = (data.rc.left, data.rc.top, data.rc.right, data.rc.bottom)
        if proposal != self.last_proposal:
            self.last_proposal = proposal
            self._send(ABM_SETPOS, data)
            self.approved = (data.rc.left, data.rc.top, data.rc.right, data.rc.bottom)
        left, top, right, bottom = self.approved
        if right <= left or bottom <= top:
            raise OSError("当前屏幕没有足够空间放置字幕条。")
        return left, top, right - left, bottom - top

    def place(self, rectangle):
        if rectangle is None:
            return
        left, top, width, height = rectangle
        z = win32con.HWND_BOTTOM if self.full_screen else win32con.HWND_TOPMOST
        flags = win32con.SWP_NOACTIVATE
        flags |= win32con.SWP_HIDEWINDOW if self.arranging else win32con.SWP_SHOWWINDOW
        win32gui.SetWindowPos(self.hwnd, z, left, top, width, height, flags)
        self.z_changed = False

    def maintain(self):
        if self.needs_registration:
            self.register()
        if self.window_changed:
            self.window_changed = False
            self._send(ABM_WINDOWPOSCHANGED, self._data())
        if self.activated:
            self.activated = False
            self._send(ABM_ACTIVATE, self._data())

    def close(self):
        if self.registered:
            self.registered = False
            self._send(ABM_REMOVE, self._data())
        if win32gui.IsWindow(self.hwnd):
            set_window_proc(self.hwnd, win32con.GWL_WNDPROC, self.previous_proc)


class CaptionDock:
    def __init__(self, root, messages, monitor):
        self.root = root
        self.messages = messages
        self.mode = "both"
        self.scale = 100
        self.dpi = 96
        self.status = "等候课堂字幕"
        self.captions = {lang: ["", "", ""] for lang in ("zh", "en")}
        self.rectangle = None
        self.closed = False
        self.failure = None

        root.withdraw()
        root.overrideredirect(True)
        root.title("法律课 · 底部字幕条")
        root.configure(background=BACKGROUND)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.languages = {}
        self.text = {}
        self.typefaces = {}
        tk.Frame(root, background=ACCENT, height=2).pack(side="top", fill="x")
        self.content = tk.Frame(root, background=BACKGROUND)
        self.content.pack(fill="both", expand=True)
        self.content.columnconfigure(1, weight=1)
        self.controls = tk.Frame(self.content, background=BACKGROUND)
        self.controls.grid(row=0, column=2, rowspan=2, sticky="ne", padx=(8, 12), pady=9)
        tk.Button(
            self.controls, text="×", command=self.close, borderwidth=0,
            font=("Segoe UI", 17), background="#23364e", foreground=FOREGROUND,
            activebackground="#38536c", activeforeground=FOREGROUND, cursor="hand2", width=2,
        ).pack(side="right")
        self.state = tk.Label(
            self.controls, text=self.status, background=BACKGROUND, foreground=PREVIOUS,
            font=("Microsoft YaHei UI", 9), justify="right", anchor="e",
        )
        self.state.pack(side="right", padx=(0, 10))
        for language, label, family in (
            ("zh", "中", "Microsoft YaHei UI"), ("en", "EN", "Segoe UI"),
        ):
            self.languages[language] = tk.Label(
                self.content, text=label, background=BACKGROUND, foreground=ACCENT,
                font=("Microsoft YaHei UI", 10, "bold"), width=3,
            )
            face = self.typefaces[language] = font.Font(root=root, family=family)
            body = self.text[language] = tk.Text(
                self.content, background=BACKGROUND, foreground=FOREGROUND, font=face, width=1,
                relief="flat", borderwidth=0, highlightthickness=0, padx=0, pady=0,
                wrap="char" if language == "zh" else "word", takefocus=False, cursor="arrow",
            )
            body.tag_configure("previous", foreground=PREVIOUS)
            body.tag_configure("draft", foreground=IN_PROGRESS)

        root.update_idletasks()
        hwnd = win32gui.GetAncestor(root.winfo_id(), win32con.GA_ROOT)
        if not hwnd:
            raise OSError("无法创建底部字幕窗口。")
        style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        style &= ~win32con.WS_EX_APPWINDOW
        style |= win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE
        win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, style)
        left, top, _, _ = win32api.GetMonitorInfo(monitor)["Monitor"]
        win32gui.SetWindowPos(
            hwnd, 0, left + 8, top + 8, 10, 10,
            win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER,
        )
        self.appbar = AppBar(hwnd, monitor)

    def open(self):
        self.appbar.register()
        self.reflow()
        self.root.deiconify()
        self.root.update_idletasks()
        self.appbar.place(self.rectangle)
        self.render()
        self.root.after(30, self.update)

    def reflow(self):
        self.dpi = user32.GetDpiForWindow(self.appbar.hwnd) or 96
        visible = LANGUAGES[self.mode]
        dpi_factor = self.dpi / 96
        row_lines = 1 if self.mode == "both" else 2
        wanted = 0
        for language, canvas in self.text.items():
            self.languages[language].grid_remove()
            canvas.grid_remove()
        for index, language in enumerate(visible):
            base = 32 if language == "zh" else 24
            if self.mode == "en":
                base = 28
            face = self.typefaces[language]
            face.configure(size=-round(base * self.scale / 100 * dpi_factor))
            wanted += row_lines * face.metrics("linespace")
            self.languages[language].grid(row=index, column=0, padx=(10, 8), sticky="n")
            self.text[language].configure(height=row_lines)
            self.text[language].grid(row=index, column=1, sticky="ew", pady=(2, 1))
        base_height = 106 if self.mode == "both" else 92
        height = max(round(base_height * dpi_factor), wanted + round(24 * dpi_factor))
        self.rectangle = self.appbar.reserve(height)
        _, _, width, height = self.rectangle
        self.root.geometry(f"{width}x{height}")
        top_padding = max(3, (height - wanted) // 2 - 4)
        self.content.pack_configure(pady=(top_padding, 0))
        self.appbar.place(self.rectangle)

    def render(self):
        self.state.configure(text=self.status[:24])
        for lane in LANGUAGES[self.mode]:
            previous, current, draft = self.captions[lane]
            text = self.text[lane]
            text.configure(state="normal")
            text.delete("1.0", "end")
            if self.mode != "both":
                preceding = current if draft else previous
                if preceding:
                    text.insert("end", preceding + "\n", "previous")
            if draft:
                text.insert("end", draft, "draft")
            elif current:
                text.insert("end", current)
            text.configure(state="disabled")
            text.see("end-1c")

    def consume(self, data):
        kind = data.get("type")
        if not isinstance(kind, str):
            return False
        if kind == "settings":
            mode, scale = data.get("language"), data.get("scale")
            mode = mode if isinstance(mode, str) and mode in LANGUAGES else self.mode
            scale = max(80, min(150, scale)) if type(scale) is int else self.scale
            if (mode, scale) != (self.mode, self.scale):
                self.mode, self.scale = mode, scale
                self.appbar.needs_layout = True
        elif kind == "clear":
            self.captions = {lang: ["", "", ""] for lang in self.captions}
            self.status = "等候课堂字幕"
        elif kind == "segment":
            value = data.get("value")
            if not isinstance(value, dict):
                return False
            language, text = value.get("language"), value.get("text")
            if isinstance(language, str) and language in self.captions and isinstance(text, str) and text.strip():
                _, current, _ = self.captions[language]
                self.captions[language] = [current, " ".join(text.split()), ""]
        elif kind == "partial":
            value = data.get("value")
            if (
                isinstance(value, list) and len(value) == 2
                and isinstance(value[0], str) and value[0] in self.captions
                and isinstance(value[1], str)
            ):
                self.captions[value[0]][2] = " ".join(value[1].split())
        elif kind == "status":
            value = data.get("value")
            if isinstance(value, str):
                self.status = value
        return kind in {"settings", "clear", "segment", "partial", "status"}

    def update(self):
        dirty = False
        try:
            for _ in range(200):
                try:
                    data = self.messages.get_nowait()
                except queue.Empty:
                    break
                if data.get("type") == "close":
                    self.close()
                    return
                dirty |= self.consume(data)
            self.appbar.maintain()
            if self.appbar.needs_layout:
                self.reflow()
                dirty = True
            elif self.appbar.z_changed:
                self.appbar.place(self.rectangle)
            if dirty:
                self.render()
        except (OSError, win32api.error, tk.TclError) as error:
            self.failure = error
            self.close()
            return
        self.root.after(30, self.update)

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.appbar.close()
            finally:
                self.root.destroy()


def listen(messages):
    pending = b""
    try:
        # A raw pipe read can be left blocked when the user closes the window directly.
        # BufferedReader would keep its lock held during interpreter shutdown.
        descriptor = sys.stdin.fileno()
        while chunk := os.read(descriptor, 16384):
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                try:
                    data = json.loads(line)
                except (UnicodeDecodeError, ValueError):
                    continue
                if isinstance(data, dict):
                    messages.put(data)
                    if data.get("type") == "close":
                        return
    except OSError:
        pass
    finally:
        messages.put({"type": "close"})


def reply(kind, **fields):
    packet = json.dumps({"type": kind, **fields}, ensure_ascii=False).encode("utf-8")
    sys.stdout.buffer.write(packet + b"\n")
    sys.stdout.buffer.flush()


def main():
    messages = queue.SimpleQueue()
    threading.Thread(target=listen, args=(messages,), daemon=True).start()
    # Ask for physical monitor coordinates before creating any windows.
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    dock = None
    try:
        monitor = win32api.MonitorFromPoint(win32gui.GetCursorPos(), win32con.MONITOR_DEFAULTTONEAREST)
        dock = CaptionDock(tk.Tk(), messages, monitor)
        dock.open()
        reply("ready")
    except (OSError, win32api.error, tk.TclError) as error:
        reply("error", value=str(error))
        if dock:
            dock.close()
        return 1
    try:
        dock.root.mainloop()
        if dock.failure:
            print(str(dock.failure), file=sys.stderr)
            return 1
    finally:
        dock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
