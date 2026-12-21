"""Opt-in release check followed by an explicit, signed Windows update."""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk
import webbrowser

from . import __version__
from .dashboard import FONT, INK, SOFT, PANEL, BLUE, GREEN, GOLD
from . import release_update


def build(page, *, checker=None, browser=None, updater=None, update_notice=""):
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
    line(f"当前版本  {__version__}    ·    Windows x64 稳定通道", 11, SOFT)
    status = line(update_notice or "尚未检查更新", 12, BLUE, True)
    actions = tk.Frame(card, bg=PANEL)
    actions.pack(fill="x", pady=(0, 12))
    line("仅在你点击时访问 GitHub，不上传账号、会话或使用记录。"
         "一键更新会先验证发布签名；只重启 CCC，保留本机数据。"
         if updater else "仅在你点击时访问 GitHub，不上传账号、会话或使用记录。"
         "此安装方式请从官方发行页手动更新。", 10, SOFT)
    notes = line("", 10)
    results = Queue()
    timer = None
    live = True
    release = None
    mode = None

    def work(fn, q, value, is_install):
        try:
            if is_install:
                value = fn(value, lambda done, total: q.put(("progress", (done, total))))
            else:
                value = fn(value)
            q.put(("result", value))
        except (release_update.UpdateUnavailable, ValueError) as exc:
            q.put(("error", str(exc)))
        except Exception:
            q.put(("error", "未能完成操作，旧版未替换。请稍后重试或使用官方发行页。"
                          if is_install else "未能读取发行信息，请稍后重试。"))

    def poll():
        nonlocal timer, release, mode
        timer = None
        if not live:
            return
        while True:
            try:
                kind, value = results.get_nowait()
            except Empty:
                if mode:
                    timer = page.after(100, poll)
                return
            if kind == "progress":
                done, total = value
                status.configure(text=f"正在下载更新 · {min(100, done * 100 // max(1, total))}%", fg=BLUE)
                continue
            finished, mode = mode, None
            if kind == "error":
                check_button.state(["!disabled"])
                if finished == "install":
                    install_button.state(["!disabled"])
                status.configure(text="更新未安装" if finished == "install" else "检查失败", fg=GOLD)
                notes.configure(text=value)
                return
            if finished == "install":
                status.configure(text="下载和验证已完成，准备重启 CCC", fg=GREEN)
                try:
                    updater.apply(value, install_notice)
                except (OSError, ValueError, RuntimeError) as exc:
                    check_button.state(["!disabled"])
                    install_button.state(["!disabled"])
                    status.configure(text="更新未安装", fg=GOLD)
                    notes.configure(text=str(exc))
                return
            check_button.state(["!disabled"])
            release = value
            heading, color = {
                "newer": ("有新版本  " + value.version, BLUE),
                "current": ("已是最新稳定版  " + value.version, GREEN),
                "ahead": ("当前版本高于公开稳定版  " + value.version, SOFT),
            }[value.state]
            status.configure(text=heading, fg=color)
            notes.configure(text=("发行说明\n" + value.notes) if value.notes else "发行说明见官方发行页。")
            if updater and updater.eligible(value):
                install_button.state(["!disabled"])
                install_button.pack(side="left", padx=(0, 8), before=website_button)
            return

    def step(name, fn, value):
        nonlocal timer, mode
        mode = name
        check_button.state(["disabled"])
        install_button.state(["disabled"])
        Thread(target=work, args=(fn, results, value, name == "install"),
               name="ccc-public-release", daemon=True).start()
        timer = page.after(100, poll)

    def check():
        nonlocal release
        if not live or check_button.instate(["disabled"]):
            return
        release = None
        install_button.pack_forget()
        status.configure(text="正在检查更新…", fg=BLUE)
        notes.configure(text="")
        step("check", checker, __version__)

    def install():
        if not live or not updater or not release or install_button.instate(["disabled"]):
            return
        status.configure(text="正在验证发行签名并下载…", fg=BLUE)
        notes.configure(text="若有正在执行或即将启动的任务，下载完成后会等任务空闲再安装。")
        step("install", updater.prepare, release)

    def install_notice(text, failed):
        if not live:
            return
        status.configure(text=text, fg=GOLD if failed else BLUE)
        if failed:
            check_button.state(["!disabled"])
            install_button.state(["!disabled"])

    def open_page():
        try:
            if browser(release_update.RELEASES):
                return
        except (webbrowser.Error, OSError):
            pass
        notes.configure(text="可在浏览器打开：" + release_update.RELEASES)

    check_button = ttk.Button(actions, text="检查更新", command=check, style="Primary.TButton")
    check_button.pack(side="left", padx=(0, 8))
    install_button = ttk.Button(actions, text="下载并更新", command=install, style="Primary.TButton")
    website_button = ttk.Button(actions, text="打开官方发行页", command=open_page)
    website_button.pack(side="left")

    def destroy(event):
        nonlocal live, timer
        if event.widget is page:
            live = False
            if timer is not None:
                page.after_cancel(timer)
                timer = None
    page.bind("<Destroy>", destroy, add="+")
