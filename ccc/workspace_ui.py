"""A history filter only. This control cannot change the scheduler or login."""
import tkinter as tk
from tkinter import ttk
from datetime import datetime

from .workspaces import label


class HistoryScope:
    def __init__(self, parent, store):
        self.store = store
        self.pinned = None
        self.key = None
        self.choices = {}
        self.row = ttk.Frame(parent)
        self.row.pack(fill="x", padx=10, pady=(0, 5))
        ttk.Label(self.row, text="查看工作区").pack(side="left", padx=(0, 8))
        self.selection = tk.StringVar(master=parent)
        self.box = ttk.Combobox(self.row, state="readonly", width=29, textvariable=self.selection)
        self.box.pack(side="left")
        self.box.bind("<<ComboboxSelected>>", self._select)
        self.hint = ttk.Label(self.row)
        self.hint.pack(side="left", padx=12)
        self.update()

    def _select(self, _event):
        selected = self.selection.get()
        if selected in self.choices:
            self.pinned = self.choices[selected]
            self.refresh()

    def update(self):
        with self.store.lock:
            active = self.store.get("account")
            plans = self.store.workspace_plans()
        if self.pinned not in plans or self.pinned == active:
            self.pinned = None
        self.key = self.pinned or active
        choices = {"当前 · " + label(active, plans.get(active), plans): None}
        for key, plan in plans.items():
            if key and key != active:
                choices[label(key, plan, plans)] = key
        if self.choices != choices:
            self.choices = choices
            self.box.configure(values=tuple(choices))
        self.selection.set(next(name for name, value in choices.items() if value == self.pinned))
        hint = "仅筛选历史，调度跟随 Codex 当前登录"
        if self.pinned:
            hint = "历史工作区 · 暂无额度采样"
            last = self.store.last_sample(self.key)
            if last:
                try:
                    stamp = datetime.fromtimestamp(last["ts"]).strftime("%m-%d %H:%M")
                    hint = (f"历史读数 {stamp}   五小时剩 {100-last['five']:g}%"
                            f"   每周剩 {100-last['week']:g}%")
                except (ValueError, TypeError, OSError, OverflowError):
                    hint = "历史工作区 · 读数待核实"
        self.hint.configure(text=hint)

    def build(self, parent, builder):
        self.render = builder(parent, self)
        return self.refresh

    def refresh(self):
        self.update()
        return self.render()

    def history(self, since=0):
        return self.store.history(since, account=self.key)

    def openings(self, since=0):
        return self.store.openings(since, account=self.key)

    def usage_rows(self, since=0):
        return self.store.workspace_usage(since, account=self.key)
