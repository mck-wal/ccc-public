"""About and updates page: app-native check, explicit external page, no automatic install."""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk
import webbrowser

from . import __version__
from .dashboard import FONT, INK, SOFT, PANEL, BLUE, GREEN, GOLD
from . import release_update


def build(page, *, checker=None, browser=None):
    checker = checker or release_update.check_release
    browser = browser or webbrowser.open
    card = tk.Frame(page, bg=PANEL)
    card.pack(fill="both", expand=True, padx=4, pady=4)
    def line(text, size=10, color=INK, bold=False):
        widget = tk.Label(card, text=text, bg=PANEL, fg=color, anchor="w", justify="left",
                          font=(FONT, size, "bold" if bold else "normal"), wraplength=580)
        widget.pack(fill="x", pady=(0, 7))
        return widget
    line("Codex Control Center", 17, INK, True)
    line(f"当前版本  {__version__}    ·    Windows x64 稳定版渠道", 11, SOFT)
    status = line("尚未检查更新", 12, BLUE, True)
    actions = tk.Frame(card, bg=PANEL)
    actions.pack(fill="x", pady=(0, 12))
    line("仅在点击检查时连接 GitHub，不上传账户、会话或使用记录。"
         "当前通过官方发行页手动更新，不会自动安装、重启或中断任务。", 9, SOFT)
    notes = line("", 10)
    results = Queue()
    timer = None
    live = True
    # Keep Tk objects out of the worker, including its exception frames.
    def work(fn, q, current):
        try:
            q.put((fn(current), None))
        except release_update.UpdateUnavailable as exc:
            q.put((None, str(exc)))
        except Exception:
            q.put((None, "未能读取发行信息，请稍后重试"))
    def poll():
        nonlocal timer
        timer = None
        if not live:
            return
        try:
            result, error = results.get_nowait()
        except Empty:
            timer = page.after(100, poll)
            return
        button.state(["!disabled"])
        if error:
            status.configure(text="检查失败", fg=GOLD)
            notes.configure(text=error)
            return
        heading, color = {
            "newer": ("有新版本  " + result.version, BLUE),
            "current": ("已是最新稳定版  " + result.version, GREEN),
            "ahead": ("当前版本高于公开稳定版  " + result.version, SOFT),
        }[result.state]
        status.configure(text=heading, fg=color)
        notes.configure(text=("发行说明\n" + result.notes) if result.notes else "发行说明请见官方发行页。")
    def check():
        nonlocal timer
        if not live or button.instate(["disabled"]):
            return
        button.state(["disabled"])
        status.configure(text="正在检查更新…", fg=BLUE)
        notes.configure(text="")
        Thread(target=work, args=(checker, results, __version__), name="ccc-public-release", daemon=True).start()
        timer = page.after(100, poll)
    def open_page():
        try:
            if browser(release_update.RELEASES):
                return
        except (webbrowser.Error, OSError):
            pass
        notes.configure(text="请在浏览器打开：" + release_update.RELEASES)
    button = ttk.Button(actions, text="检查更新", command=check, style="Primary.TButton")
    button.pack(side="left", padx=(0, 8))
    ttk.Button(actions, text="打开官方发行页", command=open_page).pack(side="left")
    def destroy(event):
        nonlocal live, timer
        if event.widget is page:
            live = False
            if timer is not None:
                page.after_cancel(timer)
                timer = None
    page.bind("<Destroy>", destroy, add="+")
