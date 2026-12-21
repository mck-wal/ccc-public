"""Compact, filterable run log. Rendering does not mutate the stored event ledger."""
from dataclasses import dataclass
import re
import tkinter as tk
from .typography import TIME_INK, font
from tkinter import ttk

from .clock_ui import format_ts, localize_dated_text
from .dashboard import BG, FONT, INK, LINE, PANEL, SOFT

LOG_LEVELS = {
    "error": ("失败", "#ff9eab", "#35252c"),
    "warning": ("待处理", "#ffd18b", "#302c24"),
    "success": ("完成", "#85ddb3", "#1c2e29"),
    "info": ("信息", "#a6b9c9", "#1c252d"),
}
FILTERS = (("all", "全部"), ("error", "失败"), ("warning", "待处理"),
           ("success", "完成"), ("info", "信息"))


def log_level(message):
    """Do not mistake a negated failure or expected offline state for an error."""
    t = str(message)
    if t.startswith(("Codex 已关闭", "Codex 已重新打开", "Codex 已打开", "Codex 桌面宿主已打开")):
        return "info" if t.startswith("Codex 已关闭") else "success"
    t = re.sub(r"(?:未发生|未检测到|未出现|无|没有|没有发生)(?:实际)?(?:错误|异常|失败)", "", t)
    if re.search(r"失败|出错|报错|异常退出|错误|exception|failed|traceback", t, re.I):
        return "error"
    if re.search(r"需核对|待核对|未核实|无法|未成功|不确定|未确认|超时|拒绝|暂停|中断|未能", t):
        return "warning"
    if re.search(r"成功|已完成|已恢复|已确认|已启动|已保存|已导出|已续作", t):
        return "success"
    return "info"


@dataclass(frozen=True)
class LogRow:
    latest: int
    oldest: int
    message: str
    level: str
    count: int = 1

    def text(self):
        msg = localize_dated_text(self.message)
        return msg if self.count == 1 else f"{msg}  ×{self.count}（自 {format_ts(self.oldest, '%H:%M:%S')}）"


def grouped_events(events):
    """Fold exact adjacent repeats ≤5 min apart, without changing chronology."""
    grouped = []
    for ts, msg in events:
        msg = str(msg)
        if grouped and msg == grouped[-1].message and 0 <= grouped[-1].oldest-ts <= 300:
            latest = grouped[-1]
            grouped[-1] = LogRow(latest.latest, ts, msg, latest.level, latest.count+1)
        else:
            grouped.append(LogRow(ts, ts, msg, log_level(msg)))
    return tuple(grouped)


def _offset_for(old, new, visible_line):
    line = 1
    for previous in old:
        end = line+previous.text().count("\n")+1
        if visible_line < end:
            # A new duplicate extends a row, but should not move the user's viewport.
            matches = [i for i, row in enumerate(new)
                       if row.message == previous.message and row.oldest <= previous.latest <= row.latest]
            if matches:
                return 1+visible_line-line+sum(x.text().count("\n")+1 for x in new[:matches[0]])
            return None
        line = end
    return None


class RunLog:
    def __init__(self, parent):
        self.events = None
        self.rows = self.visible = ()
        self.filter = "all"
        self.desktop = None
        header = tk.Frame(parent, bg=PANEL, padx=12, pady=10)
        header.pack(fill="x", pady=(0, 8))
        self.title = tk.Label(header, text="最近运行", font=font("section"),
                              fg=INK, bg=PANEL, anchor="w")
        self.title.pack(anchor="w")
        self.context = tk.Label(header, text="", font=font("caption"), fg=SOFT, bg=PANEL, anchor="w")
        self.context.pack(anchor="w", pady=(1, 7))
        toolbar = tk.Frame(header, bg=PANEL)
        toolbar.pack(fill="x")
        self.buttons = {}
        for key, caption in FILTERS:
            button = ttk.Button(toolbar, text=caption, command=lambda k=key: self.set_filter(k))
            button.pack(side="left", padx=(0, 5))
            self.buttons[key] = button
        self.latest = ttk.Button(toolbar, text="回到最新", style="Quiet.TButton",
                                 command=lambda: self.view.yview_moveto(0))
        self.latest.pack(side="right")
        body = tk.Frame(parent, bg=BG, highlightthickness=1, highlightbackground=LINE)
        body.pack(fill="both", expand=True)
        self.view = tk.Text(body, font=font("body"), height=6, borderwidth=0, wrap="word",
                            padx=13, pady=9, spacing1=4, spacing3=4,
                            background=BG, foreground=INK, state="disabled")
        self.view.tag_configure("log-time", foreground=TIME_INK, font=font("caption"))
        self.view.tag_configure("log-empty", foreground=SOFT)
        for key, (_, fg, bg) in LOG_LEVELS.items():
            self.view.tag_configure("log-"+key, foreground=fg, background=bg)
            if key in ("error", "warning"):
                self.view.tag_configure("log-message-"+key, foreground=fg)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.view.yview)
        self.view.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.view.pack(fill="both", expand=True)

    def set_filter(self, key):
        if key not in dict(FILTERS) or key == self.filter:
            return
        self.filter = key
        self._render(reset=True)

    def render(self, events, desktop=None):
        events = tuple(events)
        if self.desktop != desktop or self.events is None:
            self.desktop = desktop
            note = "Codex 已关闭 · 打开后恢复检查  |  " if desktop == "closed" else ""
            self.context.configure(text=note+"最近 100 条原始记录，按时间倒序。相邻的重复项已合并。")
        if self.events == events:
            return
        self.events = events
        self.rows = grouped_events(events)
        self._render()

    def _render(self, reset=False):
        c = self.view
        rows = tuple(r for r in self.rows if self.filter == "all" or r.level == self.filter)
        for key, caption in FILTERS:
            count = sum(1 for r in self.rows if key == "all" or r.level == key)
            self.buttons[key].configure(text=f"{caption}  {count}",
                                       style="Primary.TButton" if key == self.filter else "Quiet.TButton")
        if rows == self.visible and not reset and c.get("1.0", "end-1c"):
            return
        first = 0 if reset else c.yview()[0]
        top_line, top_col = map(int, c.index("@0,0").split("."))
        anchor = _offset_for(self.visible, rows, top_line) if first > 0 else None
        self.visible = rows
        c.configure(state="normal")
        c.delete("1.0", "end")
        if not rows:
            c.insert("1.0", "没有符合筛选条件的记录。" if self.rows else "暂无操作记录。", "log-empty")
        for i, row in enumerate(rows):
            if i:
                c.insert("end", "\n")
            c.insert("end", f"{format_ts(row.latest, '%m-%d %H:%M:%S')}   ", "log-time")
            c.insert("end", f" {LOG_LEVELS[row.level][0]} ", "log-"+row.level)
            c.insert("end", f"   {row.text()}",
                     "log-message-"+row.level if row.level in ("error", "warning") else ())
        c.configure(state="disabled")
        if anchor is not None:
            c.yview(f"{anchor}.{top_col}")
        else:
            c.yview_moveto(first)
