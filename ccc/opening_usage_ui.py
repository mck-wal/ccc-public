"""A focused, read-only view of Token usage for five-hour window openings."""

from bisect import bisect_right
from collections import defaultdict
from datetime import datetime
from .clock_ui import format_dt, format_ts
import csv
import math
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from time import time
from .token_display import compact, exact
from .typography import PRIMARY_INK, SECONDARY_INK, LABEL_INK, TIME_INK, font


BG = "#0e1114"
PANEL = "#181c20"
PANEL_ALT = "#20262c"
BORDER = "#272e34"
TEXT = PRIMARY_INK
MUTED = SECONDARY_INK
BLUE = "#568fc5"
ORANGE = "#c47a4c"
GREEN = "#4b9878"
GREY = "#697782"


PERIODS = ("本月", "7天", "30天", "90天", "1年", "全部")
STATE_LABELS = {
    "confirmed": "已观察到开窗",
    "pending": "待确认",
    "failed": "失败",
    "unknown": "未知",
}
STATE_COLORS = {
    "confirmed": GREEN,
    "pending": BLUE,
    "failed": ORANGE,
    "unknown": GREY,
}
STACK_ORDER = ("confirmed", "pending", "failed", "unknown")
TOKEN_FIELDS = ("total", "input", "cached", "output", "reasoning")
PERCENT_FIELDS = ("five_before", "five_after", "week_before", "week_after")
TIME_FIELDS = ("five_reset_before", "five_reset_after", "week_reset_before", "week_reset_after", "after_at", "confirmed_at")
TURN_LABELS = {"sending":"准备发送","accepted":"已受理","completed":"已完成","failed":"失败",
               "stopped":"停止","interrupted":"中断","uncertain":"结果未知"}

def _bounded_percent(value):
    n=_number(value)
    return n if n is not None and 0<=n<=100 else None

def _fmt_percent(value):
    return "—" if value is None else f"{value:g}%"



def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _token_total(value):
    if type(value) is int:
        return value if value >= 0 else None
    number = _number(value)
    if number is None or number < 0 or not number.is_integer():
        return None
    return int(number)


def _period_segment_index(x, width):
    """Map a pointer to the visible period segment at the actual canvas width."""
    width = max(6.0, float(width))
    if width <= 6:
        return 0
    segment = (width - 6.0) / len(PERIODS)
    return min(len(PERIODS) - 1, max(0, int((float(x) - 3.0) / segment)))


def _period_start(period, now=None):
    current = time() if now is None else _number(now)
    if current is None:
        current = time()
    if period == "全部":
        return 0
    if period == "本月":
        local = datetime.fromtimestamp(current)
        return int(local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())
    days = {"7天": 7, "30天": 30, "90天": 90, "1年": 365}
    return int(current - days.get(period, 0) * 86400)


def _read_rows(store, period="全部", now=None):
    """Read only opening receipts. Ordinary session usage is never consulted."""
    until = time() if now is None else _number(now)
    if until is None:
        until = time()
    since = _period_start(period, until)
    records = store.openings(since)
    rows = []
    for record in records or ():
        if not isinstance(record, dict):
            continue
        stamp = _number(record.get("ts"))
        if stamp is None or stamp < since or stamp > until:
            continue
        state = record.get("state")
        if state not in STATE_LABELS:
            state = "unknown"
        reset = _number(record.get("reset"))
        model = record.get("model")
        rows.append({
            "ts": stamp,
            "reset": reset if reset is not None and reset > 0 else None,
            "model": str(model).strip() if model is not None and str(model).strip() else "—",
            **{key:_token_total(record.get(key)) for key in TOKEN_FIELDS},
            **{key:_bounded_percent(record.get(key)) for key in PERCENT_FIELDS},
            **{key:_number(record.get(key)) for key in TIME_FIELDS},
            "effort": record.get("effort") or "—",
            "turn_status": TURN_LABELS.get(record.get("turn_status"),"—"),
            "state": state,
        })
    rows.sort(key=lambda row: row["ts"], reverse=True)
    return rows, since


def _metrics(rows):
    known = [row["total"] for row in rows if row.get("total") is not None]
    return {
        "success": sum(row.get("state") == "confirmed" for row in rows),
        "total": sum(known),
        "average": sum(known) / len(known) if known else None,
        "missing": len(rows) - len(known),
        "known_count": len(known),
    }


def _group_rows(rows, group_by="day"):
    groups = defaultdict(lambda: {
        "values": dict.fromkeys(STACK_ORDER, 0), "known": 0, "missing": 0,
    })
    for row in rows:
        try:
            local = datetime.fromtimestamp(row["ts"])
        except (KeyError, ValueError, TypeError, OSError, OverflowError):
            continue
        key = local.strftime("%Y-%m" if group_by == "month" else "%Y-%m-%d")
        group = groups[key]
        total = row.get("total")
        if total is None:
            group["missing"] += 1
            continue
        state = row.get("state") if row.get("state") in STATE_LABELS else "unknown"
        group["known"] += 1
        group["values"][state] += total
    return [
        {**group, "key": key,
         "total": sum(group["values"].values()) if group["known"] else None}
        for key, group in sorted(groups.items())
    ]

def _format_tokens(value):
    return compact(value)


def _format_compact(value):
    return compact(round(value))


def _stamp(value, pattern, *, machine=False):
    if value is None:
        return "—"
    try:
        return datetime.fromtimestamp(value).strftime(pattern) if machine else format_ts(value,pattern)
    except (ValueError, TypeError, OSError, OverflowError):
        return "—"


def _rounded_rectangle(canvas, x1, y1, x2, y2, radius, **options):
    radius = min(radius, (x2 - x1) / 2, (y2 - y1) / 2)
    points = (
        x1 + radius, y1, x2 - radius, y1,
        x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2,
        x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius,
        x1, y1 + radius, x1, y1,
    )
    return canvas.create_polygon(points, smooth=True, splinesteps=16, **options)


def _opening_column(group):
    """Date, compact Token and coverage; all are visible without interaction."""
    total = group["total"]
    missing = group["missing"]
    return (
        group["key"],
        compact(total),
        f"缺 {missing:,} 条" if missing else "",
    )


def _draw_chart(canvas, rows, group_by="day", *, older=0, groups=None):
    # Free registered Tk callbacks on resize/data refresh.
    for sequence, funcid in getattr(canvas, "_opening_bindings", ()):
        canvas.unbind(sequence, funcid)
    canvas._opening_bindings = ()
    canvas.delete("all")
    width = canvas.winfo_width()
    height = canvas.winfo_height()
    if width <= 1:
        width = canvas.winfo_reqwidth()
    if height <= 1:
        height = canvas.winfo_reqheight()

    axis_style = font("axis")
    amount_style = font("label")
    axis_font = tkfont.Font(root=canvas, font=axis_style)
    amount_font = tkfont.Font(root=canvas, font=amount_style)
    line_height = max(axis_font.metrics("linespace"), amount_font.metrics("linespace"))
    groups = _group_rows(rows, group_by) if groups is None else groups
    count = len(groups)
    if not groups:
        canvas.create_text(width / 2, height / 2, text="暂无自动开启记录",
                           fill=MUTED, font=axis_style)
        return 0, 0, 0, 1

    top = max(line_height / 2 + 2, 6)
    gap = line_height + 1
    bottom = height - 3 * gap - 5
    plot_height = bottom - top
    if width < 50 or plot_height < 5:
        return 0, 0, count, 1

    # Keep the same scale when paging, so successive bars can be compared.
    maximum = max(group["total"] or 0 for group in groups)
    known = any(group["total"] is not None for group in groups)
    scale = maximum or 1
    tick_count = min(4, max(2, int(plot_height / (line_height + 2)) + 1))
    ticks = [(i / (tick_count - 1), _format_compact(maximum * i / (tick_count - 1)))
             for i in range(tick_count)] if maximum else [(0, "0")]
    columns = [_opening_column(group) for group in groups]
    minimum_slot = max(
        max(axis_font.measure(date), amount_font.measure(amount), axis_font.measure(coverage))
        for date, amount, coverage in columns
    ) + 14
    right = width - 8
    scale_left = 13 + max(axis_font.measure(label) for _, label in ticks)
    show_scale = known and right - scale_left >= minimum_slot
    left = scale_left if show_scale else 8
    plot_width = right - left
    capacity = max(1, int(plot_width // minimum_slot))
    end = count - min(max(0, older), count - 1)
    start = max(0, end - capacity)
    visible = groups[start:end]
    for ratio, label in ticks if show_scale else [(0, "")]:
        y = bottom - plot_height * ratio
        canvas.create_line(left, y, right, y, fill=BORDER, width=1)
        if label:
            canvas.create_text(left - 7, y, text=label, anchor="e",
                               fill=MUTED, font=axis_style)

    slot = plot_width / len(visible)
    bar_width = min(32, slot * 0.60)
    rectangles = []
    for index, (group, (date, amount, coverage)) in enumerate(zip(visible, columns[start:end])):
        center = left + slot * (index + 0.5)
        x0, x1 = center - bar_width / 2, center + bar_width / 2
        y = bottom
        cumulative = 0
        for state in STACK_ORDER:
            state_total = group["values"][state]
            if not state_total:
                continue
            cumulative += state_total
            top_of_segment = max(top, bottom - max(1, plot_height * (cumulative / scale)))
            if top_of_segment < y:
                canvas.create_rectangle(x0, top_of_segment, x1, y,
                                        fill=STATE_COLORS[state], outline="")
            y = top_of_segment
        if group["total"] is None:
            canvas.create_line(x0, bottom - 3, x1, bottom - 3, fill=MUTED, dash=(2, 2),
                               tags="opening_missing")
            y = bottom - 7
        elif group["total"] == 0:
            canvas.create_line(x0, bottom - 1, x1, bottom - 1, fill=GREEN,
                               width=2, tags="opening_zero")
            y = bottom - 4
        rectangles.append((x0, y, x1, bottom))
        canvas.create_text(center, bottom + 3, text=date, anchor="n", fill=TIME_INK,
                           font=axis_style, tags="opening_date")
        canvas.create_text(center, bottom + gap + 3, text=amount, anchor="n",
                           fill=MUTED if group["total"] is None else TEXT,
                           font=amount_style, tags="opening_amount")
        if coverage:
            canvas.create_text(center, bottom + 2 * gap + 3, text=coverage, anchor="n",
                               fill="#e2a37b", font=axis_style, tags="opening_coverage")

    hover_index = None

    def clear_hover(_event=None):
        nonlocal hover_index
        canvas.delete("opening_hover")
        hover_index = None

    def show_hover(event):
        nonlocal hover_index
        if not (left <= event.x < right and top <= event.y < height):
            clear_hover()
            return
        index = min(len(visible) - 1, int((event.x - left) / slot))
        if index == hover_index:
            return
        clear_hover()
        hover_index = index
        # Outline only: no tooltip or fill that could cover a value or a bar.
        if visible[index]["total"] is not None:
            canvas.create_rectangle(*rectangles[index], outline=TEXT,
                                    width=1, tags="opening_hover")

    def show_exact(event):
        if left <= event.x < right and top <= event.y < height:
            index = min(len(visible) - 1, int((event.x - left) / slot))
            group = visible[index]
            messagebox.showinfo("精确 Token 数量", f"{group['key']}  {exact(group['total'])}",
                                parent=canvas)
            return "break"

    canvas._opening_bindings = tuple((sequence, canvas.bind(sequence, handler)) for sequence, handler in (
        ("<Motion>", show_hover), ("<Leave>", clear_hover), ("<Double-Button-1>", show_exact),
    ))
    return start, end, count, capacity


def build(parent, store):
    """Pack the opening-usage page into parent and return its no-argument refresh."""
    page = tk.Frame(parent, bg=BG)
    page.pack(fill="both", expand=True)
    current = {"period": "全部", "group_by": "day", "rows": [], "metrics": {},
               "chart_right": None, "chart_groups": [], "chart_capacity": 1,
               "table_period": None, "table_rows": None}

    header = tk.Frame(page, bg=BG)
    header.pack(fill="x", padx=20, pady=(14, 8))
    heading = tk.Frame(header, bg=BG)
    heading.pack(side="left", fill="x", expand=True)
    tk.Label(
        heading, text="自动开启用量", bg=BG, fg=TEXT,
        font=font("title"), anchor="w",
    ).pack(anchor="w")
    tk.Label(
        heading, text="仅统计 CCC 为开启五小时窗口发出的请求 Token",
        bg=BG, fg=MUTED, font=font("caption"), anchor="w",
    ).pack(anchor="w", pady=(2, 0))

    def button(parent_frame, text, command, active=False, compact=False):
        return tk.Button(
            parent_frame, text=text, command=command,
            bg="#2b3945" if active else PANEL_ALT,
            fg="#c8e0f5" if active else MUTED,
            activebackground="#344653", activeforeground=TEXT,
            relief="flat", bd=0, highlightthickness=0,
            padx=9 if compact else 12, pady=4 if compact else 6,
            font=font("caption"), cursor="hand2",
        )

    def export_csv():
        rows = current["rows"]
        if not rows:
            messagebox.showinfo("导出自动开启用量", "当前时段没有可导出的开启记录。", parent=page)
            return
        path = filedialog.asksaveasfilename(
            parent=page,
            title="导出本页自动开启用量",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv")],
            initialfile=datetime.now().strftime("CCC-自动开启用量-%Y%m%d.csv"),
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(("请求时间","模型","推理强度","轮次状态","额度观察","总 Token","输入 Token",
                    "缓存输入 Token","输出 Token","推理 Token","五小时已用%（前）","五小时已用%（后）",
                    "每周已用%（前）","每周已用%（后）","五小时重置（前）","五小时重置（后）",
                    "每周重置（前）","每周重置（后）","后采样时间","窗口观察时间","已观察到的重置"))
                for row in rows:
                    display="%Y-%m-%d %H:%M:%S"
                    writer.writerow((_stamp(row["ts"],display,machine=True),row["model"],row["effort"],row["turn_status"],
                        STATE_LABELS[row["state"]],
                        *("" if row[k] is None else row[k] for k in TOKEN_FIELDS+PERCENT_FIELDS),
                        *("" if row[k] is None else _stamp(row[k],display,machine=True) for k in TIME_FIELDS),
                        "" if row["reset"] is None else _stamp(row["reset"],display,machine=True)))
        except OSError as exc:
            messagebox.showerror("导出失败", f"无法写入文件（{type(exc).__name__}）。", parent=page)
            return
        messagebox.showinfo("导出完成", f"已导出 {len(rows):,} 条自动开启记录。", parent=page)

    button(header, "导出本页 CSV", export_csv).pack(side="right", padx=(8, 0), pady=(4, 0))

    period_bar = tk.Frame(page, bg=BG)
    period_bar.pack(fill="x", padx=20, pady=(0, 9))
    period_canvas = tk.Canvas(
        period_bar, bg=BG, width=450, height=36,
        highlightthickness=0, bd=0, cursor="hand2", takefocus=True,
    )
    period_canvas.pack(side="left", fill="x", expand=True)

    def draw_periods():
        period_canvas.delete("all")
        width = max(6, period_canvas.winfo_width())
        height = max(36, period_canvas.winfo_height())
        _rounded_rectangle(
            period_canvas, 1, 1, width - 1, height - 1, 13,
            fill=PANEL_ALT, outline="",
        )
        segment = (width - 6) / len(PERIODS)
        selected = PERIODS.index(current["period"])
        _rounded_rectangle(
            period_canvas,
            4 + selected * segment, 4,
            4 + (selected + 1) * segment, height - 4, 10,
            fill="#2b3945", outline="",
        )
        for index, label in enumerate(PERIODS):
            period_canvas.create_text(
                4 + (index + 0.5) * segment, height / 2,
                text=label,
                fill="#c8e0f5" if index == selected else MUTED,
                font=font("caption"),
            )

    def select_period(value):
        current["period"] = value
        current["chart_right"] = None
        draw_periods()
        refresh()

    def click_period(event):
        period_canvas.focus_set()
        width = max(6, period_canvas.winfo_width())
        index = _period_segment_index(event.x, width)
        select_period(PERIODS[index])

    def keyboard_period(index):
        select_period(PERIODS[max(0, min(index, len(PERIODS)-1))])
        return "break"

    period_canvas.bind("<Button-1>", click_period)
    period_canvas.bind("<Left>", lambda _: keyboard_period(PERIODS.index(current["period"])-1))
    period_canvas.bind("<Right>", lambda _: keyboard_period(PERIODS.index(current["period"])+1))
    period_canvas.bind("<Home>", lambda _: keyboard_period(0))
    period_canvas.bind("<End>", lambda _: keyboard_period(len(PERIODS)-1))

    period_canvas.bind("<Configure>", lambda _event: draw_periods())
    draw_periods()

    summary = tk.Frame(page, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    summary.pack(fill="x", padx=20, pady=(0, 9))
    metric_specs = (
        ("success", "观察到窗口", "次"),
        ("total", "已知总 Token", "Token"),
        ("average", "有读数的单次平均", "Token / 次"),
        ("missing", "缺失读数", "次"),
    )
    metric_values = {}
    for index, (key, label, unit) in enumerate(metric_specs):
        cell = tk.Frame(summary, bg=PANEL)
        cell.pack(side="left", fill="both", expand=True, padx=(12, 9), pady=7)
        tk.Label(cell, text=label, bg=PANEL, fg=LABEL_INK, font=font("label"), anchor="w").pack(anchor="w")
        value = tk.Label(cell, text="—", bg=PANEL, fg=TEXT, font=font("value"), anchor="w")
        value.pack(anchor="w", pady=(2, 0))
        tk.Label(cell, text=unit, bg=PANEL, fg=MUTED, font=font("caption"), anchor="w").pack(anchor="w")
        metric_values[key] = value
        if key in ("total", "average"):
            value.configure(cursor="hand2")
            value.bind("<Double-Button-1>", lambda _event, metric=key: show_exact_metric(metric))
        if index < len(metric_specs) - 1:
            tk.Frame(summary, bg=BORDER, width=1).pack(side="left", fill="y", pady=12)

    chart_panel = tk.Frame(page, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    chart_panel.pack(fill="x", padx=20, pady=(0, 9))
    chart_header = tk.Frame(chart_panel, bg=PANEL)
    chart_header.pack(fill="x", padx=14, pady=(9, 1))
    chart_titles = tk.Frame(chart_header, bg=PANEL)
    chart_titles.pack(side="left", fill="x", expand=True)
    tk.Label(chart_titles, text="请求 Token 趋势", bg=PANEL, fg=TEXT,
             font=font("section"), anchor="w").pack(anchor="w")
    tk.Label(chart_titles, text="柱下固定显示日期和用量；双击某柱查看精确数",
             bg=PANEL, fg=MUTED, font=font("caption"), anchor="w").pack(anchor="w", pady=(1, 0))
    group_buttons = {}

    def select_group(value):
        current["group_by"] = value
        current["chart_right"] = None
        for label, item in group_buttons.items():
            item.configure(
                bg="#2b3945" if label == value else PANEL_ALT,
                fg="#c8e0f5" if label == value else MUTED,
            )
        redraw_chart()

    group_bar = tk.Frame(chart_header, bg=PANEL)
    group_bar.pack(side="right", anchor="n")
    for label, value in (("按天", "day"), ("按月", "month")):
        item = button(group_bar, label, lambda selected=value: select_group(selected),
                      active=value == current["group_by"], compact=True)
        item.pack(side="left", padx=(4, 0))
        group_buttons[value] = item

    legend = tk.Frame(chart_panel, bg=PANEL)
    legend.pack(fill="x", padx=14, pady=(5, 0))
    for state in STACK_ORDER:
        tk.Label(legend, text="●", bg=PANEL, fg=STATE_COLORS[state],
                 font=font("caption")).pack(side="left")
        tk.Label(legend, text=STATE_LABELS[state], bg=PANEL, fg=MUTED,
                 font=font("caption")).pack(side="left", padx=(3, 13))

    chart_line = tkfont.Font(root=page, font=font("label")).metrics("linespace")
    chart = tk.Canvas(chart_panel, bg=PANEL, highlightthickness=0,
                      width=1, height=max(120, chart_line * 7 + 6))
    chart.pack(fill="x", padx=10, pady=(0, 2))
    chart_nav = tk.Frame(chart_panel, bg=PANEL)
    chart_nav.pack(fill="x", padx=14, pady=(0, 6))

    def page_chart(direction):
        keys = current["chart_groups"]
        if keys:
            right = current["chart_right"]
            end = len(keys) if right is None else max(1, bisect_right(keys, right))
            new_end = max(1, min(len(keys), end + direction * current["chart_capacity"]))
            current["chart_right"] = keys[new_end-1] if new_end < len(keys) else None
            redraw_chart()

    def latest():
        current["chart_right"] = None
        redraw_chart()

    older_button = button(chart_nav, "‹ 较早", lambda: page_chart(-1), compact=True)
    newer_button = button(chart_nav, "较新 ›", lambda: page_chart(1), compact=True)
    latest_button = button(chart_nav, "回到最新", latest, compact=True)
    older_button.pack(side="left", padx=(0, 4))
    newer_button.pack(side="left", padx=(0, 4))
    latest_button.pack(side="left", padx=(0, 8))
    chart_span = tk.Label(chart_nav, text="", bg=PANEL, fg=TIME_INK, font=font("caption"), anchor="w")
    chart_span.pack(side="left", fill="x", expand=True)

    detail_panel = tk.Frame(page, bg=PANEL, highlightthickness=1, highlightbackground=BORDER)
    detail_panel.pack(fill="both", expand=True, padx=20, pady=(0, 14))
    detail_header = tk.Frame(detail_panel, bg=PANEL)
    detail_header.pack(fill="x", padx=14, pady=(9, 6))
    tk.Label(detail_header, text="开启明细", bg=PANEL, fg=TEXT,
             font=font("section"), anchor="w").pack(side="left")
    row_count = tk.Label(detail_header, text="0 条记录", bg=PANEL, fg=MUTED,
                         font=font("caption"), anchor="e")
    row_count.pack(side="right")

    table_frame = tk.Frame(detail_panel, bg=PANEL)
    table_frame.pack(fill="both", expand=True, padx=10)
    style = ttk.Style(page)
    style.configure(
        "OpeningUsage.Treeview",
        background=PANEL, fieldbackground=PANEL, foreground=TEXT,
        rowheight=max(27, chart_line + 6), borderwidth=0, font=font("table"),
    )
    style.configure(
        "OpeningUsage.Treeview.Heading",
        background=PANEL_ALT, foreground="#bdc9d2", relief="flat",
        borderwidth=0, font=font("label"),
    )
    style.map(
        "OpeningUsage.Treeview",
        background=[("selected", "#2b3945")],
        foreground=[("selected", TEXT)],
    )
    style.configure(
        "OpeningUsage.Vertical.TScrollbar",
        background=PANEL_ALT, troughcolor=BG, bordercolor=PANEL,
        arrowcolor=MUTED, relief="flat",
    )
    columns = ("ts", "model", "state", "total", "reset")
    tree = ttk.Treeview(
        table_frame, columns=columns, show="headings", height=5,
        style="OpeningUsage.Treeview", selectmode="browse",
    )
    headings = (
        ("ts", "请求时间", 190, "w"),
        ("model", "模型", 220, "w"),
        ("state", "额度观察", 110, "center"),
        ("total", "独立 Token", 145, "e"),
        ("reset", "下次重置", 190, "w"),
    )
    for key, label, width, anchor in headings:
        tree.heading(key, text=label, anchor=anchor)
        tree.column(key, width=width, minwidth=70, anchor=anchor, stretch=key == "model")
    tree.tag_configure("confirmed", foreground="#83b69d")
    tree.tag_configure("pending", foreground="#8eb8dc")
    tree.tag_configure("failed", foreground="#d7a27f")
    tree.tag_configure("unknown", foreground=MUTED)
    scrollbar = ttk.Scrollbar(
        table_frame, orient="vertical", command=tree.yview,
        style="OpeningUsage.Vertical.TScrollbar",
    )
    xscrollbar = ttk.Scrollbar(
        table_frame, orient="horizontal", command=tree.xview,
    )
    tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=xscrollbar.set)
    tree.grid(row=0, column=0, sticky="nsew")
    scrollbar.grid(row=0, column=1, sticky="ns")
    xscrollbar.grid(row=1, column=0, sticky="ew")
    table_frame.rowconfigure(0, weight=1)
    table_frame.columnconfigure(0, weight=1)

    status = tk.Label(
        detail_panel, text="", bg=PANEL, fg=MUTED,
        font=font("caption"), anchor="w", justify="left",
    )
    status.pack(fill="x", padx=14, pady=(5, 9))

    def show_exact_metric(key):
        value = current["metrics"].get(key)
        if value is None:
            return
        if key == "average":
            exact = f"{value:,.2f}".rstrip("0").rstrip(".")
            label = "有读数的单次平均"
        else:
            exact = f"{value:,}"
            label = "已知总 Token"
        messagebox.showinfo("精确 Token 数量", f"{label}  {exact}", parent=page)

    exact_rows = {}

    def show_exact_row(event):
        if tree.identify_region(event.x, event.y) != "cell":
            return
        row = exact_rows.get(tree.identify_row(event.y))
        if row is None:
            return
        amount = "—" if row["total"] is None else f"{row['total']:,}"
        messagebox.showinfo(
            "精确 Token 数量",
            f"请求时间  {_stamp(row['ts'], '%Y-%m-%d %H:%M:%S')}\n"
            f"模型  {row['model']} · {row['effort']}\n"
            f"轮次  {row['turn_status']}；额度  {STATE_LABELS[row['state']]}\n"
            f"总 Token  {amount}\n"
            +"  ·  ".join(f"{label} {row[key]:,}" if row[key] is not None else f"{label} —"
                           for key,label in zip(TOKEN_FIELDS[1:],("输入","缓存输入","输出","推理")))
            +"\n"
            +f"五小时已用  {_fmt_percent(row['five_before'])} → {_fmt_percent(row['five_after'])}\n"
            +f"每周已用  {_fmt_percent(row['week_before'])} → {_fmt_percent(row['week_after'])}\n"
            +"账户额度变化包含并发活动，不等于本次模型请求的独立花费。",
            parent=page,
        )

    tree.bind("<Double-1>", show_exact_row)

    def redraw_chart():
        if page.winfo_exists():
            groups = _group_rows(current["rows"], current["group_by"])
            keys = current["chart_groups"] = [group["key"] for group in groups]
            right = current["chart_right"]
            end = len(keys) if right is None else max(1, bisect_right(keys, right))
            start, end, count, capacity = _draw_chart(
                chart, current["rows"], current["group_by"],
                older=len(keys)-end, groups=groups,
            )
            current["chart_capacity"] = capacity
            chart_span.configure(
                text=(f"{keys[start]} 至 {keys[end-1]} · {count:,} 个有记录时段"
                      if end else "")
            )
            older_button.configure(state="normal" if start > 0 else "disabled")
            newer_button.configure(state="normal" if end and end < count else "disabled")
            latest_button.configure(state="normal" if right is not None and count else "disabled")

    chart.bind("<Configure>", lambda _event: redraw_chart())

    def refresh():
        if not page.winfo_exists():
            return
        try:
            rows, _since = _read_rows(store, current["period"])
        except Exception as exc:
            rows = []
            read_error = type(exc).__name__
        else:
            read_error = None
        current["rows"] = rows
        values = _metrics(rows)
        current["metrics"] = values
        metric_values["success"].configure(text=f"{values['success']:,}")
        metric_values["total"].configure(text=_format_tokens(values["total"]) if values["known_count"] else "—")
        metric_values["average"].configure(
            text=_format_tokens(round(values["average"])) if values["average"] is not None else "—"
        )
        metric_values["missing"].configure(text=f"{values['missing']:,}")
        row_count.configure(text=f"{len(rows):,} 条记录")
        same_period = current["table_period"] == current["period"]
        if not same_period or rows != current["table_rows"]:
            old_rows = tree.get_children()
            position = tree.yview()[0]
            top = (old_rows[min(len(old_rows)-1, round(position*len(old_rows)))]
                   if same_period and old_rows and position > 0 else None)
            selection = tree.selection() if same_period else ()
            tree.delete(*old_rows)
            exact_rows.clear()
            seen = defaultdict(int)
            for row in rows:
                stamp = row["ts"].hex()
                seen[stamp] += 1
                iid = f"opening_{stamp}_{seen[stamp]}"
                tree.insert("", "end", iid=iid, values=(
                    _stamp(row["ts"], "%Y-%m-%d %H:%M:%S"),
                    row["model"],
                    STATE_LABELS[row["state"]],
                    _format_tokens(row["total"]),
                    _stamp(row["reset"], "%Y-%m-%d %H:%M"),
                ), tags=(row["state"],))
                exact_rows[iid] = row
            if selection and selection[0] in exact_rows:
                tree.selection_set(selection[0])
                tree.focus(selection[0])
            tree.yview_moveto(list(exact_rows).index(top)/len(exact_rows) if top in exact_rows else 0)
            current["table_period"] = current["period"]
            current["table_rows"] = rows

        if read_error:
            status.configure(text=f"读取自动开启记录失败（{read_error}）。")
        elif not rows:
            status.configure(text="当前时段没有自动开启记录。普通会话 Token 不会计入本页。")
        elif values["known_count"] == 0:
            status.configure(
                text="旧版记录没有保存自动开启请求的 Token 读数。总量与平均值显示为 —，缺失值不会按 0 计算。"
            )
        elif values["missing"]:
            status.configure(
                text=f"总量与平均值只统计有读数的请求，另有 {values['missing']:,} 条记录缺少 Token 读数。"
            )
        else:
            status.configure(text="仅统计 CCC 自动开启五小时窗口的请求 Token，普通会话 Token 不在此页。")
        status.configure(text=f"{status.cget('text')} 双击 Token 数值或明细行可查看精确数，CSV 保留完整数值。")
        page.after_idle(redraw_chart)

    refresh()
    return refresh
