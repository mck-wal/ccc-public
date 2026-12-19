"""UI helper for an optional local-time submission deadline."""

from datetime import datetime
from .clock_ui import format_ts, INPUT_HINT, parse_local_datetime
import re
import time
from tkinter import StringVar, ttk

PRESETS = ("不限", "预约后 30 分钟", "预约后 1 小时", "自定义时间")


def parse(text):
    value=parse_local_datetime(text)
    if not 2000 <= value.year <= 2099:
        raise ValueError("年份必须在 2000 到 2099 之间")
    try:
        stamp = int(value.timestamp())
        if datetime.fromtimestamp(stamp) != value:
            raise ValueError("本机时区中不存在该时间，请重新选择。")
    except (OSError, OverflowError):
        raise ValueError("本机时区无法表示该时间，请重新选择。") from None
    return value


def resolve_deadline(choice, text, due, now):
    if choice == PRESETS[0]:
        return 0
    if choice in PRESETS[1:3]:
        if not due:
            raise ValueError("先指定预约时间，再设置相对最迟提交时间。")
        stamp = int(due) + (1800 if choice == PRESETS[1] else 3600)
        if stamp <= now:
            raise ValueError("最迟提交时间已过，请调整预约时间或时限。")
        return stamp
    if not text.strip():
        raise ValueError("请输入最迟提交时间，或选择“不限”。")
    stamp = int(parse(text).timestamp())
    if due and stamp <= due:
        raise ValueError("最迟提交时间必须晚于预约时间。")
    if stamp <= now:
        raise ValueError("最迟提交时间已过，请选择未来时间或清空。")
    return stamp


def build(parent, deadline=0):
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=2)
    title = ttk.Label(row, text="最迟提交")
    mode = StringVar(value="自定义时间" if deadline else "不限")
    mode_widget = ttk.Combobox(row, textvariable=mode, values=PRESETS, state="readonly", width=19)
    entry = ttk.Entry(row, width=24)
    if deadline:
        entry.insert(0, format_ts(deadline))
    hint = ttk.Label(row, text=INPUT_HINT)

    def reflow(_event=None):
        width = max(1, row.winfo_width())
        for widget in (title, mode_widget, entry, hint):
            widget.grid_forget()
        if width >= 600:
            title.grid(row=0, column=0, sticky="w", padx=(0, 6))
            mode_widget.grid(row=0, column=1, sticky="w")
            entry.grid(row=0, column=2, sticky="w", padx=6)
            hint.grid(row=1, column=1, columnspan=2, sticky="w", pady=(2, 0))
            hint.configure(wraplength=max(180, width - 150))
            row.grid_columnconfigure(1, weight=0)
            row.grid_columnconfigure(2, weight=1)
        else:
            title.grid(row=0, column=0, sticky="w", padx=(0, 6))
            mode_widget.grid(row=0, column=1, columnspan=2, sticky="ew")
            entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=0, pady=(3, 0))
            hint.grid(row=2, column=1, columnspan=2, sticky="w", pady=(2, 0))
            hint.configure(wraplength=max(160, width - 75))
            row.grid_columnconfigure(1, weight=1)
            row.grid_columnconfigure(2, weight=1)

    row.bind("<Configure>", reflow)
    def changed(*_):
        if mode.get() == "不限":
            entry.delete(0, "end")
    mode.trace_add("write", changed)

    def collect(due=None):
        return resolve_deadline(mode.get(), entry.get().strip(), due, time.time())
    return collect
