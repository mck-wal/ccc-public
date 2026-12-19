"""Five-hour quota window history and usage dashboard."""
from collections import defaultdict
from datetime import date, datetime, time as datetime_time, timedelta
from .clock_ui import format_dt, format_ts
import math
from .quota_chart import History, remaining, fmt, paint, legend
import tkinter as tk
from tkinter import messagebox, ttk
from time import time
from .token_display import compact
from .wheel_guard import register_scroll_area


BG = "#11151d"
CARD = "#1b2230"
TEXT = "#eff4fc"
MUTED = "#a4b2c8"
BLUE = "#71b4ff"
GREEN = "#56d6ae"
ORANGE = "#f4bc70"
PURPLE = "#bb9bff"
GRID = "#303b4d"
WINDOW_SECONDS = 5 * 60 * 60
MAX_TREE_ROWS = 500
MAX_CHART_POINTS = 500


def _epoch(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


def _tokens(value):
    return value if type(value) is int and 0 <= value < 2**63 else None


def _model_label(openings):
    models = sorted({row.get("model").strip() for row in openings
                     if isinstance(row.get("model"), str) and row["model"].strip()})
    if not models:
        return "未知"
    return models[0] if len(models) == 1 else f"{len(models)} 个模型"


def _opening_state(openings):
    states = {row.get("state") for row in openings}
    if "confirmed" in states:
        return "已确认"
    if "pending" in states:
        return "待确认"
    if "failed" in states:
        return "请求失败"
    return "状态未知"


def aggregate_windows(openings, usage_rows, history):
    """Align complete turns to five-hour windows using their confirmed reset epoch.

    A quota sample with zero use is deliberately not enough to create a window.
    It may describe the continuously moving reset time of an idle account.
    """
    windows = {}
    unaligned_openings = []
    unaligned_usage = []

    def ensure(reset):
        return windows.setdefault(reset, {
            "reset": reset,
            "start": reset - WINDOW_SECONDS,
            "openings": [],
            "usage": [],
            "samples": [],
            "active_history": False,
        })

    # A reset may vary by a second between samples. Prefer the confirmed reset,
    # then the most frequent one. Idle snapshots never create a window.
    from collections import Counter
    candidates=Counter(_epoch(r.get("five_reset")) for r in history
        if type(r.get("five")) in (int,float) and 0 < r["five"] <= 100)
    known={_epoch(r.get("reset")) for r in openings if r.get("state")=="confirmed"}
    known.discard(None)
    for end,_ in candidates.most_common():
        if end and not any(abs(end-t)<=2 for t in known):
            known.add(end)
    aliases={}
    for sample in sorted(history,key=lambda row:_epoch(row.get("ts")) or 0):
        end=_epoch(sample.get("five_reset"))
        used=sample.get("five")
        if not end or type(used) not in (int,float) or not 0<=used<=100:
            continue
        if end not in aliases:
            aliases[end]=min((t for t in known if abs(t-end)<=2),key=lambda t:abs(t-end),default=None)
        reset=aliases[end]
        if reset is None:
            continue
        window=ensure(reset)
        window["active_history"] |= used>0
        window["samples"].append(sample)

    for row in openings:
        reset = _epoch(row.get("reset"))
        if reset is None:
            unaligned_openings.append(row)
            continue
        ensure(reset)["openings"].append(row)

    assignable = [
        window for window in windows.values()
        if window["active_history"] or any(
            row.get("state") == "confirmed" for row in window["openings"]
        )
    ]
    for row in usage_rows:
        stamp = _epoch(row.get("ts"))
        if stamp is None:
            unaligned_usage.append(row)
            continue
        matches = [
            window for window in assignable
            if window["start"] <= stamp < window["reset"]
        ]
        # Overlapping reset intervals are ambiguous. Keep those turns separate.
        if len(matches) == 1:
            matches[0]["usage"].append(row)
        else:
            unaligned_usage.append(row)

    result = []
    for reset, window in windows.items():
        request_rows = sorted(window["openings"], key=lambda row: _epoch(row.get("ts")) or 0)
        turn_rows = sorted(window["usage"], key=lambda row: _epoch(row.get("ts")) or 0)
        opening_total = sum(_tokens(row.get("total")) or 0 for row in request_rows)
        session_total = sum(_tokens(row.get("total")) or 0 for row in turn_rows)
        sample_values = [
            float(row["five"]) for row in window["samples"]
            if isinstance(row.get("five"), (int, float)) and not isinstance(row.get("five"), bool)
        ]
        if window["active_history"] or any(row.get("state") == "confirmed" for row in request_rows):
            state = "已开窗"
        else:
            state = _opening_state(request_rows)
        result.append({
            **window,
            "state_label": state,
            "model_label": _model_label(request_rows),
            "opening_count": len(request_rows),
            "opening_total": opening_total,
            "session_count": len(turn_rows),
            "session_total": session_total,
            "five_first": sample_values[0] if sample_values else None,
            "five_last": sample_values[-1] if sample_values else None,
        })
    result.sort(key=lambda row: row["reset"], reverse=True)

    if unaligned_openings:
        result.append({
            "key": "unaligned_openings",
            "reset": None,
            "start": None,
            "openings": sorted(unaligned_openings, key=lambda row: _epoch(row.get("ts")) or 0),
            "usage": [],
            "samples": [],
            "active_history": False,
            "state_label": "重置时间缺失",
            "model_label": _model_label(unaligned_openings),
            "opening_count": len(unaligned_openings),
            "opening_total": sum(_tokens(row.get("total")) or 0 for row in unaligned_openings),
            "session_count": 0,
            "session_total": 0,
            "five_first": None,
            "five_last": None,
        })
    if unaligned_usage:
        result.append({
            "key": "unaligned_usage",
            "reset": None,
            "start": None,
            "openings": [],
            "usage": sorted(unaligned_usage, key=lambda row: _epoch(row.get("ts")) or 0),
            "samples": [],
            "active_history": False,
            "state_label": "无对应窗口",
            "model_label": "会话记录",
            "opening_count": 0,
            "opening_total": 0,
            "session_count": len(unaligned_usage),
            "session_total": sum(_tokens(row.get("total")) or 0 for row in unaligned_usage),
            "five_first": None,
            "five_last": None,
        })
    return result


def hourly_summary(usage_rows, openings):
    """Return recorded-hour totals without treating missing hours as zero."""
    buckets = {}
    for row in usage_rows:
        stamp = _epoch(row.get("ts"))
        if stamp is None:
            continue
        hour = datetime.fromtimestamp(stamp).replace(minute=0, second=0, microsecond=0)
        bucket = buckets.setdefault(hour, {"hour": hour, "turns": 0, "tokens": 0,
                                           "openings": 0, "opening_tokens": 0})
        total = _tokens(row.get("total"))
        bucket["turns"] += 1
        if total is not None:
            bucket["tokens"] += total
    for row in openings:
        stamp = _epoch(row.get("ts"))
        if stamp is None:
            continue
        hour = datetime.fromtimestamp(stamp).replace(minute=0, second=0, microsecond=0)
        bucket = buckets.setdefault(hour, {"hour": hour, "turns": 0, "tokens": 0,
                                           "openings": 0, "opening_tokens": 0})
        bucket["openings"] += 1
        bucket["opening_tokens"] += _tokens(row.get("total")) or 0

    result = []
    previous = None
    for hour in sorted(buckets):
        row = dict(buckets[hour])
        row["change"] = row["tokens"] - previous["tokens"] if previous else None
        row["gap_hours"] = int((hour - previous["hour"]).total_seconds() // 3600) if previous else None
        result.append(row)
        previous = row
    return list(reversed(result))


def session_summary(usage_rows):
    groups = {}
    for row in usage_rows:
        thread_id = row.get("thread_id")
        key = ("thread", thread_id) if isinstance(thread_id, str) and thread_id else ("legacy",)
        group = groups.setdefault(key, {
            "thread_id": thread_id if key[0] == "thread" else None,
            "title": row.get("title") or ("旧记录（无会话 ID）" if key[0] == "legacy" else "（无标题）"),
            "models": set(),
            "turns": [],
            "total": 0,
            "cached": 0,
            "latest": 0,
        })
        model = row.get("model")
        if isinstance(model, str) and model:
            group["models"].add(model)
        group["turns"].append(row)
        group["total"] += _tokens(row.get("total")) or 0
        group["cached"] += _tokens(row.get("cached")) or 0
        group["latest"] = max(group["latest"], _epoch(row.get("ts")) or 0)

    result = []
    for group in groups.values():
        models = sorted(group["models"])
        group["model"] = models[0] if len(models) == 1 else ("多个模型" if models else "未知")
        group["count"] = len(group["turns"])
        group["turns"].sort(key=lambda row: _epoch(row.get("ts")) or 0, reverse=True)
        result.append(group)
    return sorted(result, key=lambda row: (row["total"], row["latest"]), reverse=True)


def chart_points(rows):
    """Build cumulative complete-turn token points for a selected window."""
    ordered = sorted(
        (row for row in rows if _epoch(row.get("ts")) is not None),
        key=lambda row: _epoch(row.get("ts")),
    )
    total = 0
    points = []
    for row in ordered:
        value = _tokens(row.get("total"))
        if value is None:
            continue
        total += value
        points.append((_epoch(row["ts"]), total))
    if len(points) > MAX_CHART_POINTS:
        points = [
            points[round(index * (len(points) - 1) / (MAX_CHART_POINTS - 1))]
            for index in range(MAX_CHART_POINTS)
        ]
    return points


def _stamp(value, fmt="%m-%d %H:%M"):
    stamp = _epoch(value)
    if stamp is None:
        return "—"
    try:
        return format_ts(stamp,fmt)
    except (OSError, OverflowError, ValueError):
        return "—"


def _fmt_tokens(value):
    return compact(value) if isinstance(value, int) else "—"


def _range_for(period, start_text, end_text, now=None):
    now = int(time()) if now is None else int(now)
    if period == "近24小时":
        return now - 86400, now + 1
    if period == "近7天":
        return now - 7 * 86400, now + 1
    if period == "近30天":
        return now - 30 * 86400, now + 1
    if period == "全部":
        return 0, now + 1
    start = date.fromisoformat(start_text.strip())
    end = date.fromisoformat(end_text.strip())
    if end < start:
        raise ValueError("结束日期不能早于开始日期")
    since = int(datetime.combine(start, datetime_time.min).timestamp())
    until = int(datetime.combine(end + timedelta(days=1), datetime_time.min).timestamp())
    return since, until


def draw_chart(canvas,rows,window=None):
    if not window or not window.get("reset"):
        return paint(canvas,[],0,1)
    return paint(canvas,window["samples"],window["start"],window["reset"])


def build(parent, store):
    """Build the five-hour usage page and return an idempotent refresh callback."""
    page = ttk.Frame(parent)
    page.pack(fill="both", expand=True)

    toolbar = ttk.Frame(page)
    toolbar.pack(fill="x", padx=10, pady=(8, 5))
    period = tk.StringVar(master=page, value="全部")
    start_var = tk.StringVar(master=page, value=(date.today() - timedelta(days=6)).isoformat())
    end_var = tk.StringVar(master=page, value=date.today().isoformat())
    ttk.Label(toolbar, text="日期范围").pack(side="left", padx=(0, 6))
    period_box = ttk.Combobox(
        toolbar, textvariable=period,
        values=("近24小时", "近7天", "近30天", "全部", "自定义"),
        state="readonly", width=11,
    )
    period_box.pack(side="left")
    dates=ttk.Frame(toolbar)
    ttk.Label(dates,text="从").pack(side="left",padx=(8,4))
    start_entry=ttk.Entry(dates,textvariable=start_var,width=11)
    start_entry.pack(side="left")
    ttk.Label(dates,text="到").pack(side="left",padx=5)
    end_entry=ttk.Entry(dates,textvariable=end_var,width=11)
    end_entry.pack(side="left")
    ttk.Button(dates,text="应用",command=lambda: apply_period()).pack(side="left",padx=(6,0))
    date_message = tk.StringVar(master=page)
    date_note=ttk.Label(page,textvariable=date_message,foreground=MUTED)
    status = tk.StringVar(master=page, value="正在读取本地用量记录")
    ttk.Button(toolbar, text="刷新", command=lambda: _refresh(force=True)).pack(side="left", padx=8)

    summary=tk.Frame(page,bg=BG)
    summary.pack(fill="x")
    modes=ttk.Notebook(page)
    modes.pack(fill="both",expand=True,padx=6,pady=(0,5))
    overall=ttk.Frame(modes,padding=12)
    viewport=ttk.Frame(modes)
    modes.add(overall,text="全部窗口汇总")
    modes.add(viewport,text="按五小时查看")
    overview=History(overall)
    canvas = tk.Canvas(viewport, bg=BG, highlightthickness=0, width=810, height=430)
    scrollbar = ttk.Scrollbar(viewport, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scrollbar.set)
    register_scroll_area(toolbar, canvas, enabled=lambda: modes.select() == str(viewport))
    scrollbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    content = ttk.Frame(canvas)
    content_id = canvas.create_window((0, 0), window=content, anchor="nw")

    def content_configured(_event=None):
        canvas.configure(scrollregion=canvas.bbox("all"))

    def canvas_configured(event):
        canvas.itemconfigure(content_id, width=event.width)

    content.bind("<Configure>", content_configured)
    canvas.bind("<Configure>", canvas_configured)
    def wheel(event):
        if str(event.widget).startswith(str(canvas)) and not isinstance(event.widget,(ttk.Treeview,ttk.Combobox)):
            canvas.yview_scroll(int(-event.delta/120)*2,"units")
    page.bind_all("<MouseWheel>",wheel,add="+")

    cards = tk.Frame(summary, bg=BG)
    cards.pack(fill="x", padx=8, pady=(6, 8))
    card_values = []
    card_exact_values = {}

    def show_exact_card(_event, index):
        item = card_exact_values.get(index)
        if item is None:
            return
        label, amount, partial = item
        suffix = "（部分记录）" if partial else ""
        messagebox.showinfo("精确 Token 数量", f"{label}{suffix}  {amount:,}", parent=page)

    tints=("#92c9ff","#e9eff7","#a1bce2","#f2c68e","#81d7b7")
    panels=("#203246","#1b2635","#1b2635","#2c2930","#1c3031")
    for index, title in enumerate(("会话总 Token", "已统计轮次", "自动开启请求", "开启消耗 Token", "五小时窗口数")):
        surface=panels[index]
        card = tk.Frame(cards, bg=surface, padx=12, pady=9,
                        highlightthickness=1,highlightbackground="#354457")
        card.grid(row=0, column=index, sticky="nsew", padx=(0 if index == 0 else 5, 0))
        cards.columnconfigure(index, weight=1, uniform="usage-card")
        tk.Label(card, text=title, bg=surface, fg="#b6c7d7",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        value = tk.Label(card, text="—", bg=surface, fg=tints[index],
                         font=("Microsoft YaHei UI", 15, "bold"))
        value.pack(anchor="w", pady=(3, 0))
        if index in (0, 3):
            value.configure(cursor="hand2")
            value.bind("<Double-Button-1>", lambda event, card_index=index: show_exact_card(event, card_index))
        card_values.append(value)

    note = ttk.Label(viewport, textvariable=status, wraplength=940,foreground=MUTED)
    note.pack(fill="x", padx=10, pady=(0, 6),before=scrollbar)

    window_box = ttk.Frame(content)
    window_box.pack(fill="x", padx=9, pady=(3,10))
    window_columns=("start","reset","used","week","source","state","turns","tokens","request")
    window_tree=ttk.Treeview(window_box,columns=window_columns,show="headings",selectmode="browse",height=5)
    for key,title,width in zip(window_columns,("开始时间","重置时间","五小时剩余","每周剩余","开启方式","状态","轮次","会话 Token","开启 Token"),
                              (152,155,100,82,92,90,60,120,105)):
        anchor="w" if key in ("start","reset","source","state") else "e"
        window_tree.heading(key,text=title,anchor=anchor)
        window_tree.column(key,width=width,minwidth=int(width*.89),anchor=anchor)
    window_tree.tag_configure("live",foreground=GREEN)
    window_tree.tag_configure("full",foreground=ORANGE)
    window_tree.tag_configure("unknown",foreground=MUTED)
    ybar=ttk.Scrollbar(window_box,orient="vertical",command=window_tree.yview)
    xbar=ttk.Scrollbar(window_box,orient="horizontal",command=window_tree.xview)
    window_tree.configure(yscrollcommand=ybar.set,xscrollcommand=xbar.set)
    window_tree.grid(row=0,column=0,sticky="nsew")
    ybar.grid(row=0,column=1,sticky="ns")
    xbar.grid(row=1,column=0,sticky="ew")
    window_box.columnconfigure(0,weight=1)
    tabs = ttk.Notebook(content)
    tabs.pack(fill="both", expand=True, padx=8, pady=(0, 10))
    chart_box=ttk.Frame(tabs,padding=6)
    legend(chart_box)
    chart = tk.Canvas(chart_box,bg=BG,highlightthickness=0,height=185)
    chart.pack(fill="both",expand=True)
    chart_caption=ttk.Label(chart_box,text="",foreground=MUTED)
    chart_caption.pack(fill="x",pady=5)
    hourly_tab = ttk.Frame(tabs, padding=6)
    session_tab = ttk.Frame(tabs, padding=6)
    opening_tab = ttk.Frame(tabs, padding=6)
    tabs.add(chart_box,text="剩余额度")
    tabs.add(hourly_tab,text="每小时变化")
    tabs.add(session_tab,text="会话 Token")
    tabs.add(opening_tab,text="自动开启记录")

    def make_table(parent_frame, columns, headings, widths, *, height=8):
        frame = ttk.Frame(parent_frame)
        frame.pack(fill="both", expand=True)
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=height)
        for key, heading, width in zip(columns, headings, widths):
            align="w" if key in ("title","model","state","time","reset","latest") else "e"
            tree.heading(key,text=heading,anchor=align)
            tree.column(key,width=width,minwidth=min(width,85),anchor=align)
        ybar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        xbar = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        tree.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    hourly_tree = make_table(
        hourly_tab,
        ("time", "turns", "tokens", "change", "openings", "opening_tokens"),
        ("小时","轮次","会话 Token","五小时剩余","每周剩余","采样数"),
        (145,65,125,175,175,100),
    )
    session_tree = make_table(
        session_tab, ("title", "model", "turns", "tokens", "cached", "latest"),
        ("会话", "模型", "轮次", "总 Token", "缓存 Token", "最近完成"),
        (260, 150, 65, 110, 110, 145),
    )
    opening_tree = make_table(
        opening_tab, ("time", "reset", "model", "state", "total"),
        ("请求时间", "重置时间", "模型", "状态", "开启 Token"),
        (150, 150, 170, 85, 115),
    )

    exact_rows = {tree: {} for tree in (window_tree, hourly_tree, session_tree, opening_tree)}

    def show_exact_tokens(event, tree):
        if tree.identify_region(event.x, event.y) != "cell":
            return
        details = exact_rows[tree].get(tree.identify_row(event.y))
        if not details:
            return
        lines = [f"{label}  {value:,}" if value is not None else f"{label}  —"
                 for label, value in details.items()]
        messagebox.showinfo("精确 Token 数量", "\n".join(lines), parent=page)

    for tree in exact_rows:
        tree.bind("<Double-1>", lambda event, target=tree: show_exact_tokens(event, target))

    state = {
        "fingerprint": None,
        "windows": [],
        "window_by_iid": {},
        "selected_iid": None,
        "selected_rows": [],
        "drawn_window": None,
        "applied": ("全部","",""),
        "all_rows": [],
        "openings": [],
        "history": [],
        "range": (0, 0),
    }

    def selected_window():
        selection = window_tree.selection()
        iid = selection[0] if selection else state["selected_iid"]
        if iid in state["window_by_iid"]:
            return state["window_by_iid"][iid]
        return None

    def update_session_table(rows):
        groups = session_summary(rows)
        session_tree.delete(*session_tree.get_children())
        exact_rows[session_tree].clear()
        for index, group in enumerate(groups[:MAX_TREE_ROWS]):
            iid = f"session_{index}"
            session_tree.insert(
                "", "end", iid=iid,
                values=(group["title"], group["model"], group["count"],
                        _fmt_tokens(group["total"]), _fmt_tokens(group["cached"]),
                        _stamp(group["latest"], "%Y-%m-%d %H:%M")),
            )
            exact_rows[session_tree][iid] = {
                "总 Token": group["total"],
                "缓存 Token": group["cached"],
            }
    def update_selected(_event=None):
        selection = window_tree.selection()
        if not selection:
            if state["selected_iid"] and window_tree.exists(state["selected_iid"]):
                window_tree.selection_set(state["selected_iid"])
                selection = (state["selected_iid"],)
            else:
                return
        iid = selection[0]
        window = state["window_by_iid"].get(iid)
        if window is None:
            parent_iid = window_tree.parent(iid)
            window = state["window_by_iid"].get(parent_iid)
            if window is not None:
                iid = parent_iid
                window_tree.selection_set(iid)
        if window is None:
            return
        same_window = state["selected_iid"] == iid
        state["selected_iid"] = iid
        if same_window and state["drawn_window"] == window:
            return
        state["drawn_window"] = window
        details = (hourly_tree, session_tree, opening_tree)
        scrolls = [(tree.xview(), tree.yview()) for tree in details] if same_window else None
        rows = window.get("usage", [])
        state["selected_rows"] = rows
        draw_chart(chart, rows, window)
        chart_caption.configure(text=("超过 5 分钟无采样时曲线留空。"
            if window.get("reset") else "缺少窗口边界，无法归属。可切换标签查看已有记录。"))
        update_session_table(rows)
        populate_tables(rows,window["openings"],window["samples"])
        if scrolls:
            for tree,(xs,ys) in zip(details,scrolls):
                tree.xview_moveto(xs[0])
                tree.yview_moveto(ys[0])

    def populate_tables(usage_rows,opening_rows,samples=()):
        hourly_tree.delete(*hourly_tree.get_children())
        exact_rows[hourly_tree].clear()
        usage={r["hour"]:r for r in hourly_summary(usage_rows,opening_rows)}
        hours=defaultdict(list)
        for r in samples:
            stamp=_epoch(r.get("ts"))
            if stamp:
                hours[datetime.fromtimestamp(stamp).replace(minute=0,second=0,microsecond=0)].append(r)
        for index, hour in enumerate(sorted(hours.keys()|usage.keys(),reverse=True)[:MAX_TREE_ROWS]):
            row=usage.get(hour,{})
            points=hours.get(hour,[])
            def change(key):
                values=[remaining(r[key]) for r in points if remaining(r.get(key)) is not None]
                if not values:
                    return "—"
                return f"{values[0]:g}% → {values[-1]:g}%" if len(values)>1 else f"{values[0]:g}%"
            iid = f"hour_{index}"
            hourly_tree.insert("","end",iid=iid,values=(format_dt(hour,"%m-%d %H:00"),
                row.get("turns",0),_fmt_tokens(row.get("tokens")),change("five"),change("week"),len(points)))
            exact_rows[hourly_tree][iid] = {"会话 Token": row.get("tokens")}

        opening_tree.delete(*opening_tree.get_children())
        exact_rows[opening_tree].clear()
        for index, row in enumerate(sorted(opening_rows, key=lambda item: _epoch(item.get("ts")) or 0,
                                           reverse=True)[:MAX_TREE_ROWS]):
            opening_tree.insert(
                "", "end", iid=f"opening_{index}",
                values=(_stamp(row.get("ts"), "%Y-%m-%d %H:%M:%S"),
                        _stamp(row.get("reset"), "%Y-%m-%d %H:%M:%S"),
                        row.get("model") or "未知",
                        {"confirmed": "已确认", "pending": "待确认", "failed": "失败"}.get(
                            row.get("state"), "未知"),
                        _fmt_tokens(_tokens(row.get("total")))),
            )
            exact_rows[opening_tree][f"opening_{index}"] = {
                "开启 Token": _tokens(row.get("total")),
            }

    def _fingerprint(rows, history, openings, selected_range):
        # The returned dicts are detached snapshots. Keep a single reference to each one.
        return (rows,history,openings,tuple(t//60 for t in selected_range))

    def _refresh(force=False,reset_navigation=False):
        since, until = _range_for(*state["applied"])
        try:
            usage_rows = list(store.usage_rows(since))
        except Exception as exc:
            usage_rows = []
            usage_error = type(exc).__name__
        else:
            usage_error = None
        try:
            history_rows = list(store.history(since))
        except Exception as exc:
            history_rows = []
            history_error = type(exc).__name__
        else:
            history_error = None
        try:
            openings = list(store.openings(since))
        except Exception as exc:
            openings = []
            openings_error = type(exc).__name__
        else:
            openings_error = None

        usage_rows = [row for row in usage_rows if since <= (_epoch(row.get("ts")) or -1) < until]
        history_rows = [row for row in history_rows if since <= (_epoch(row.get("ts")) or -1) < until]
        openings = [row for row in openings if since <= (_epoch(row.get("ts")) or -1) < until]
        errors = (usage_error, history_error, openings_error)
        fingerprint = (_fingerprint(usage_rows, history_rows, openings, (since, until)), errors)
        if not force and fingerprint == state["fingerprint"]:
            return

        previous_selection = None if reset_navigation else state["selected_iid"]
        old_rows=window_tree.get_children()
        old_scroll=window_tree.yview()[0]
        old_top=(old_rows[min(len(old_rows)-1,round(old_scroll*len(old_rows)))]
                 if not reset_navigation and old_rows and old_scroll>0 else None)
        if reset_navigation:
            state["selected_iid"] = None
            state["drawn_window"] = None
            overview.latest()
        state["fingerprint"] = fingerprint
        state["all_rows"] = usage_rows
        state["openings"] = openings
        state["history"] = history_rows
        overview.set_rows(history_rows)
        state["range"] = (since, until)
        windows = aggregate_windows(openings, usage_rows, history_rows)
        # Missing boundaries cannot establish a five-hour interval. Keep each receipt visible.
        display=[]
        for entry in windows:
            if entry.get("key")=="unaligned_openings":
                for i,rec in enumerate(entry["openings"]):
                    display.append(dict(entry,key=f"receipt_{rec.get('ts')}_{i}",openings=[rec],at=rec.get("ts")))
            else:
                display.append(entry)
        windows=sorted(display,key=lambda w:w.get("start") or w.get("at") or 0,reverse=True)
        state["windows"] = windows
        state["window_by_iid"] = {}
        window_tree.delete(*window_tree.get_children())
        exact_rows[window_tree].clear()


        for index, window in enumerate(windows):
            reset = window.get("reset")
            if reset is None:
                iid = str(window.get("key") or f"unmapped_{index}")
            else:
                iid = f"window_{reset}"

            state["window_by_iid"][iid] = window
            samples=window["samples"]
            last=samples[-1] if samples else {}
            def pct(key):
                val=last.get(key)
                return fmt(remaining(val))
            auto=any(r.get("state")=="confirmed" for r in window["openings"])
            full=last.get("five")==100
            if reset:
                status_label="已耗尽" if full else "进行中" if reset>time() else "已结束"
                title=_stamp(window["start"])
            else:
                status_label=_opening_state(window["openings"]) if window["openings"] else "缺少采样"
                title="未归属轮次" if window["usage"] else _stamp(window.get("at"))
            totals=[_tokens(r.get("total")) for r in window["openings"]]
            amount=sum(totals) if totals and None not in totals else None
            window_tree.insert("", "end",iid=iid,
                tags=("unknown" if not reset else "full" if full else "live" if reset>time() else "old",),
                values=(title,_stamp(reset),pct("five"),pct("week"),"CCC 自动" if auto else "未知",
                        status_label,window["session_count"],_fmt_tokens(window["session_total"]) if window["usage"] else "—",
                        _fmt_tokens(amount)))
            exact_rows[window_tree][iid] = {
                "会话 Token": window["session_total"] if window["usage"] else None,
                "开启 Token": amount,
            }

        card_values[4].configure(text=str(sum(bool(w.get("reset")) or any(
            r.get("state")=="confirmed" for r in w["openings"]) for w in windows)))
        session_total = sum(_tokens(row.get("total")) or 0 for row in usage_rows)
        card_values[0].configure(text=_fmt_tokens(session_total))
        card_exact_values[0] = ("会话总 Token", session_total, False)
        card_values[1].configure(text=f"{len(usage_rows):,}")
        card_values[2].configure(text=f"{len(openings):,}")
        totals=[_tokens(r.get("total")) for r in openings]
        known=[n for n in totals if n is not None]
        card_values[3].configure(text=(_fmt_tokens(sum(known))+("（部分）" if len(totals)>len(known) else "")) if known else "—")
        card_exact_values[3] = (
            "开启消耗 Token", sum(known), len(known) < len(totals)
        ) if known else None
        candidates=list(state["window_by_iid"])
        target=previous_selection if previous_selection in candidates else next(iter(candidates),None)
        if target is not None:
            if target==previous_selection:
                top_fraction=candidates.index(old_top)/len(candidates) if old_top in candidates else old_scroll
                window_tree.yview_moveto(top_fraction)
            else:
                window_tree.yview_moveto(0)
                window_tree.see(target)
            window_tree.selection_set(target)
            window_tree.focus(target)
            update_selected()
        else:
            state["selected_iid"] = None
            state["selected_rows"] = []
            state["drawn_window"] = None
            draw_chart(chart, [])
            chart_caption.configure(text="当前日期范围内没有可显示的窗口或会话用量。")
            update_session_table([])
            populate_tables([],[])

        messages = []
        if totals and len(known)<len(totals):
            messages.append(f"{len(totals)-len(known)} 次开窗没有 Token 读数，合计仅含已知值")
        if history_error:
            messages.append(f"额度历史读取失败（{history_error}）")
        elif not history_rows:
            messages.append("暂无额度采样历史，无法独立核实窗口边界")
        elif not any(
            isinstance(row.get("five"), (int, float))
            and not isinstance(row.get("five"), bool)
            and row["five"] > 0
            and _epoch(row.get("five_reset")) is not None
            for row in history_rows
        ):
            messages.append("额度历史只有零用量滑动重置采样，未据此单独计为已开窗")
        if openings_error:
            messages.append(f"开窗记录读取失败（{openings_error}）")
        elif not openings:
            messages.append("暂无开窗请求记录")
        if usage_error:
            messages.append(f"会话用量读取失败（{usage_error}）")
        elif not usage_rows:
            messages.append("暂无完整轮次用量记录")
        unaligned = next((row for row in windows if row.get("key") == "unaligned_usage"), None)
        if unaligned:
            messages.append(f"{unaligned['session_count']} 轮用量缺少对应窗口，已单列")
        if messages:
            status.set(" · ".join(messages))
        else:
            status.set(f"已读取 {len(windows)} 个窗口 · 会话与开窗请求用量分开统计 · 空白时段不按零消耗计算")

    def refresh():
        """Public no-argument callback. Safe for repeated timer-driven calls."""
        return _refresh()

    def apply_period(_event=None):
        kind=period.get()
        chosen=(kind,start_var.get(),end_var.get()) if kind=="自定义" else (kind,"","")
        try:
            _range_for(*chosen)
        except (ValueError,OverflowError,OSError) as exc:
            date_message.set(f"日期筛选无效：{exc}")
            return
        changed=chosen!=state["applied"]
        state["applied"]=chosen
        date_message.set("")
        _refresh(force=True,reset_navigation=changed)

    def on_period_change(_event=None):
        if period.get()=="自定义":
            dates.pack(side="left",after=period_box)
            date_note.pack(fill="x",padx=10,pady=(0,4),after=toolbar)
            if state["applied"][0]!="自定义":
                date_message.set("输入起止日期后点「应用」；当前仍显示先前范围。")
        else:
            dates.pack_forget()
            date_note.pack_forget()
            apply_period()

    start_entry.bind("<Return>",apply_period)
    end_entry.bind("<Return>",apply_period)
    period_box.bind("<<ComboboxSelected>>", on_period_change)
    window_tree.bind("<<TreeviewSelect>>", update_selected)
    chart.bind("<Configure>", lambda _event: draw_chart(chart, state["selected_rows"],
                                                        selected_window()))
    return refresh
