from datetime import datetime
from .clock_ui import format_ts, INPUT_HINT, parse_local_datetime
import re
import time
import tkinter as tk
from tkinter import StringVar, ttk


PRESETS = ("有额度时尽快", "下次五小时额度重置", "下次每周额度重置", "稍后", "自定义时间")
UNGROUPED = "（不分组）"
NEW_GROUP = "＋ 新建分组"


def _reset_snapshot(store, key, now):
    if store is None:
        return None
    try:
        quota = store.get("quota")
        account = store.get("account")
        pool = store.get("pool")
        probed = store.get("last_probe")
    except Exception:
        return None
    if (not isinstance(quota, dict) or not account or quota.get("account") != account
            or quota.get("pool") != pool or quota.get("state") not in ("active", "blocked", "idle")
            or type(probed) not in (int, float) or now - probed < 0 or now - probed > 180):
        return None
    reset = quota.get(key)
    if type(reset) is not int or reset <= now:
        return None
    return reset


def _ceil_minute(timestamp):
    return ((int(timestamp) + 59) // 60) * 60


def _schedule_hint_wraplength(width):
    return max(160, int(width or 0) - 75)


def parse_local(value):
    parsed=parse_local_datetime(value)
    try:
        stamp = int(parsed.timestamp())
        if datetime.fromtimestamp(stamp) != parsed:
            raise ValueError("本机时区中不存在该时间，请重新选择。")
    except (OSError, OverflowError):
        raise ValueError("本机时区无法表示该时间，请重新选择。") from None
    return stamp


def resolve_due(choice, text, resets, now):
    if choice == PRESETS[0]:
        return 0
    if choice == PRESETS[3]:
        raise ValueError("“稍后”尚未指定时间，请选择具体日期和时分。")
    if choice.endswith("不可用：当前账户重置快照缺失或过期）"):
        raise ValueError("当前账户的额度重置快照不可用，请刷新额度或手动选择时间。")
    if choice in (PRESETS[1], PRESETS[2]):
        reset = resets.get(choice)
        if reset is None or reset <= now:
            raise ValueError("额度重置时间已失效，请刷新额度后重新选择或手动输入。")
        return _ceil_minute(reset)
    due = parse_local(text)
    if due <= now:
        raise ValueError("预约时间已过，请选择未来时间，或明确选择“有额度时尽快”。")
    return due


def build(parent, due=0, priority=1, group="", store=None, *, now=None, advanced_parent=None, reset_trigger=None):
    now = time.time() if now is None else now
    root = ttk.Frame(parent)
    root.pack(fill="x", padx=2, pady=2)

    root.grid_columnconfigure(0, weight=1)
    time_row = ttk.Frame(root)
    time_row.grid(row=0, column=0, columnspan=4, sticky="ew")
    time_row.grid_columnconfigure(1, weight=1)
    time_label = ttk.Label(time_row, text="预约时间")
    original_choice = ({"five":PRESETS[1],"week":PRESETS[2]}.get(reset_trigger[0])
                       if reset_trigger else None)
    time_var = StringVar(value=original_choice or (PRESETS[0] if not due else "自定义时间"))
    reset_options = {}
    for title, key in ((PRESETS[1], "five_reset"), (PRESETS[2], "week_reset")):
        reset = _reset_snapshot(store, key, now)
        if reset is not None:
            reset_options[title] = reset
        else:
            reset_options[f"{title}（不可用：当前账户重置快照缺失或过期）"] = None
    if original_choice and original_choice not in reset_options:
        reset_options.pop(f"{original_choice}（不可用：当前账户重置快照缺失或过期）", None)
        reset_options[original_choice]=None
    labels = [PRESETS[0], *reset_options.keys(), PRESETS[3], PRESETS[4]]
    time_changed=[False]
    time_choice = ttk.Combobox(time_row, textvariable=time_var, values=labels,
                               state="readonly", width=33)
    time_entry = ttk.Entry(time_row, width=24)
    if due:
        time_entry.insert(0, format_ts(due))
    time_hint = ttk.Label(time_row, text=INPUT_HINT)
    time_row._schedule_time_entry = time_entry
    time_row._schedule_time_hint = time_hint

    def reflow_time(_event=None):
        width = max(1, time_row.winfo_width())
        for widget in (time_label, time_choice, time_entry, time_hint):
            widget.grid_forget()
        if width >= 600:
            time_label.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
            time_choice.grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
            time_entry.grid(row=1, column=1, sticky="ew", pady=(0, 5))
            time_hint.grid(row=1, column=2, columnspan=2, sticky="w", padx=6)
            time_hint.configure(wraplength=max(180, width - 150))
        else:
            time_label.grid(row=0, column=0, sticky="w", padx=(0, 6), pady=3)
            time_choice.grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
            time_entry.grid(row=1, column=1, columnspan=3, sticky="ew", pady=(0, 3))
            time_hint.grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 5))
            time_hint.configure(wraplength=_schedule_hint_wraplength(width))
        if advanced_parent is not None and time_var.get() == PRESETS[0]:
            time_entry.grid_remove()
            time_hint.grid_remove()

    time_row._schedule_reflow = reflow_time
    time_row.bind("<Configure>", reflow_time, add="+")
    time_row.after_idle(reflow_time)

    if advanced_parent is not None:
        root = ttk.Frame(advanced_parent)
        root.pack(fill="x", padx=2, pady=2)
    ttk.Label(root, text="优先级").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=3)
    priority_var = StringVar(value={0: "高", 1: "普通", 2: "低"}.get(priority, "普通"))
    ttk.Combobox(root, textvariable=priority_var, values=("高", "普通", "低"),
                 state="readonly", width=8).grid(row=1, column=1, sticky="w", pady=3)
    ttk.Label(root, text="同等可执行条件下，高优先级先执行；同优先级按队列顺序。",
              wraplength=470).grid(row=2, column=1, columnspan=3, sticky="w", pady=(0, 4))

    ttk.Label(root, text="分组").grid(row=3, column=0, sticky="w", padx=(0, 6), pady=3)
    group_var = StringVar(value=str(group or ""))
    existing = sorted({job.get("folder", "").strip() for job in getattr(store,"current_jobs",store.jobs)()} - {""}) if store else []
    initial_choice = group if group in existing else (UNGROUPED if not group else NEW_GROUP)
    group_choice = StringVar(value=initial_choice)
    prior_choice = [initial_choice]
    ttk.Combobox(root, textvariable=group_choice,
                 values=[UNGROUPED, *existing, NEW_GROUP], state="readonly", width=20).grid(
        row=3, column=1, sticky="ew", pady=3)
    group_entry = ttk.Entry(root, textvariable=group_var, width=24)
    group_entry.grid(row=3, column=2, columnspan=2, sticky="ew", padx=(6, 0), pady=3)
    ttk.Label(root, text="新建分组时在右侧输入名称。空白即不分组。",
              wraplength=470).grid(row=4, column=1, columnspan=3, sticky="w", pady=(0, 3))

    def choose_group(*_):
        choice = group_choice.get()
        if choice == UNGROUPED:
            group_var.set("")
        elif choice == NEW_GROUP:
            if prior_choice[0] != NEW_GROUP:
                group_var.set("")
        else:
            group_var.set(choice)
        prior_choice[0] = choice
    group_choice.trace_add("write", choose_group)
    root.columnconfigure(1, weight=1)
    root.columnconfigure(2, weight=1)

    def select_time(*_):
        time_changed[0]=True
        choice = time_var.get()
        if choice == PRESETS[0]:
            time_entry.delete(0, "end")
        elif choice in reset_options:
            reset = reset_options[choice]
            if reset is None:
                time_entry.delete(0, "end")
            else:
                time_entry.delete(0, "end")
                time_entry.insert(0, format_ts(_ceil_minute(reset)))
        elif choice == PRESETS[3]:
            time_entry.delete(0, "end")
        if advanced_parent is not None:
            reflow_time()
        if choice in (PRESETS[3], PRESETS[4]) and not time_entry.get().strip():
            time_entry.focus_set()
    time_var.trace_add("write", select_time)
    time_entry.bind("<KeyPress>", lambda _e: time_var.set(PRESETS[4]))

    def collect():
        choice = time_var.get()
        current_resets = dict(reset_options)
        for title, key in ((PRESETS[1], "five_reset"), (PRESETS[2], "week_reset")):
            current_resets[title] = _reset_snapshot(store, key, time.time())
        trigger=None
        if original_choice==choice and not time_changed[0]:
            due_value=due
            if due==_ceil_minute(reset_trigger[1]):
                trigger=reset_trigger
        else:
            due_value=resolve_due(choice,time_entry.get(),current_resets,time.time())
            if choice in (PRESETS[1],PRESETS[2]):
                window="five" if choice==PRESETS[1] else "week"
                expected=current_resets[choice]
                snapshot=store.get("quota")
                observed=snapshot.get(window+"_used")
                if snapshot.get(window+"_reset")!=expected or not store.quota_usage(observed):
                    raise ValueError("额度快照已变化，请刷新后重新选择。")
                trigger=(window,expected,observed)
        priority_value = {"高": 0, "普通": 1, "低": 2}.get(priority_var.get())
        if priority_value is None:
            raise ValueError("请选择有效优先级。")
        folder = group_var.get().strip()
        return {"due": due_value, "priority": priority_value, "group": folder, "reset_trigger": trigger}
    return collect
