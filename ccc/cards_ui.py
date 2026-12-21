"""Dark, refreshable Token usage dashboard for CCC."""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from queue import SimpleQueue, Empty
from threading import Event, Thread
from datetime import datetime
from .clock_ui import format_dt, format_ts
import math
import re
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk, filedialog, messagebox

from .typography import font as typefont, PRIMARY_INK, SECONDARY_INK, LABEL_INK, TIME_INK
from .usage_charts import (
    daily_usage,
    daily_model_usage,
    filter_rows,
    local_day,
    model_usage,
    number as _number,
    range_bounds,
    source_of as _source_of,
    usage_status_label,
    remaining_percent,
    totals,
)
from .token_display import compact, compact_chart, compact_with_exact, exact
from . import token_pricing as pricing
from .account_loader import AccountLoader
from .usage_page_state import load_into_queue, normalise_parents as _normalise_parents
from .account_stats import account_label, select_usage, stats_ranking
from .scroll_viewport import FrameViewport, dashboard_body


BG = "#0e1114"
CARD = "#181c20"
FG = PRIMARY_INK
MUTED = SECONDARY_INK
BLUE = "#79a9d2"
GREEN = "#79b69a"
ORANGE = "#d5a16f"
PURPLE = "#a996c7"
BORDER = "#2a3035"
PANEL = "#20312d"
TRACK = "#252c31"
FONT = "Microsoft YaHei UI"

PAGE_SIZE = 12
INITIAL_CARD_COUNT = 2
DETAIL_PAGE_SIZE = 12
RANK_PAGE_SIZE = 6
RANGES = ("今日", "近 7 天", "近 30 天", "近 90 天", "近 1 年", "全部历史", "自定义日期")
RANGE_PRESETS = (
    ("今天", "今日", 48), ("7天", "近 7 天", 49),
    ("30天", "近 30 天", 54), ("90天", "近 90 天", 54),
    ("1年", "近 1 年", 48), ("全部", "全部历史", 50),
)
SOURCES = ("全部来源", "主会话", "子代理", "来源未知", "旧记录")
SORTS = {"消耗最多": "tokens", "最近活跃": "time"}
AGENT_MODES = ("合并子代理", "独立显示")
_METRICS = ("input", "cached", "output", "reasoning", "total")
MODEL_PALETTE = (BLUE, ORANGE, GREEN, PURPLE, "#79b7b7", "#c58f9d", "#b9b16f", "#8d9fc4")


def _stamp(value):
    try:
        stamp = float(value or 0)
        if stamp <= 0:
            return "时间未知"
        return format_ts(stamp)
    except (TypeError, ValueError, OSError, OverflowError):
        return "时间未知"


def _root_thread(thread_id, parents):
    """Return the top-level parent, handling malformed parent cycles safely."""
    current = thread_id
    path = []
    seen = {}
    while current in parents and parents[current]:
        if current in seen:
            cycle = path[seen[current]:]
            return min(cycle) if cycle else current
        seen[current] = len(path)
        path.append(current)
        current = parents[current]
    return current


def group_sessions(rows, parents=None, merge_children=True):
    """Group measured turns once, optionally combining child sessions."""
    parent_map = _normalise_parents(parents or {})
    groups = {}
    seen_turns = set()

    for index, source in enumerate(rows or ()):
        row = dict(source)
        thread_id = str(row.get("thread_id") or "").strip()
        turn_id = str(row.get("turn") or row.get("turn_id") or "").strip()
        if not turn_id:
            turn_id = f"row-{index}-{_number(row.get('ts'))}"
        if turn_id in seen_turns:
            continue
        seen_turns.add(turn_id)

        root_id = _root_thread(thread_id, parent_map) if thread_id and merge_children else thread_id
        key = f"thread:{root_id}" if root_id else f"legacy:{turn_id}"
        if key not in groups:
            groups[key] = {
                "key": key,
                "thread_id": root_id or None,
                "rows": [],
                "thread_ids": set(),
                "parent_thread_id": parent_map.get(thread_id) if thread_id and not merge_children else None,
            }
        group = groups[key]
        group["rows"].append(row)
        if thread_id:
            group["thread_ids"].add(thread_id)

    result = []
    for group in groups.values():
        group_rows = sorted(group["rows"], key=lambda item: _number(item.get("ts")), reverse=True)
        root_id = group["thread_id"]
        root_rows = [row for row in group_rows if str(row.get("thread_id") or "") == root_id] if root_id else []
        title_rows = root_rows if root_id else group_rows
        roles = [str(row.get("role") or "").strip() for row in title_rows if row.get("role")]
        role = Counter(roles).most_common(1)[0][0] if roles else "Codex 会话"
        identity = root_id or group["key"].removeprefix("legacy:")
        short_id = identity[-8:]
        title = ""
        for row in title_rows:
            candidate = " ".join(str(row.get("title") or "").split())
            row_role = " ".join(str(row.get("role") or "").split())
            # The historical importer generates exactly "<role> <thread ID suffix>".
            # Real titles may start with the same role, so do not strip prefixes.
            if candidate and candidate != f"{row_role} {short_id}":
                title = candidate[:100]
                break
        if not title:
            fallback = "父会话" if root_id and not root_rows else role
            title = f"{fallback} · …{short_id}"

        models = sorted({str(row.get("model") or "未知模型") for row in group_rows})
        thread_ids = sorted(group["thread_ids"])
        child_ids = [item for item in thread_ids if item != root_id] if root_id else []
        totals_by_metric = {
            metric: sum(_number(row.get(metric)) for row in group_rows)
            for metric in _METRICS
        }
        durations = [_number(row.get("duration_ms")) for row in group_rows if row.get("duration_ms") is not None]
        timestamps = [_number(row.get("ts")) for row in group_rows if _number(row.get("ts"))]

        result.append({
            **group,
            "rows": group_rows,
            "thread_ids": thread_ids,
            "child_thread_ids": child_ids,
            "title": title,
            "short_id": short_id,
            "role": role,
            "models": models,
            "model_label": models[0] if len(models) == 1 else f"{len(models)} 个模型",
            "rounds": len(group_rows),
            "latest_ts": max(timestamps, default=0),
            "earliest_ts": min(timestamps, default=0),
            "duration_ms": sum(durations) if durations else None,
            **totals_by_metric,
        })
    return result


def conversation_price_index(rows,parents,merge_children):
    """Use all measured turns in the selected account, not the active view filters."""
    return {session["key"]: pricing.summarize_prices(session["rows"])
            for session in group_sessions(rows,parents,merge_children) if session["thread_id"]}


def _conversation_price_summary(current, all_prices):
    selected=pricing.summarize_prices(current["rows"])
    if not current.get("thread_id"):
        return "本条旧记录 · API 参考费用",selected,None
    entire=all_prices.get(current["key"])
    if entire is None:
        return "当前筛选 · API 参考费用",selected,None
    subtotal=selected if entire[0].seen!=selected[0].seen else None
    return "整段会话 · API 参考费用",entire,subtotal


def _format_count(value):
    return compact(_number(value))


def _format_chart_count(value):
    """Show both forms when inspecting chart details."""
    return compact_with_exact(_number(value))


def _bind_exact_tokens(widget, parent, rows):
    """Let compact dashboard labels open the exact values on demand."""
    def show(_event):
        payload = "\n".join(f"{label}  {exact(value)}" for label, value in rows())
        messagebox.showinfo("精确 Token 数量", payload, parent=parent)
        return "break"

    widget.configure(cursor="hand2")
    widget.bind("<Double-Button-1>", show)


def _daily_label_indices(count, every):
    """Choose date labels while always keeping both range endpoints."""
    if count <= 0:
        return ()
    indices = list(range(0, count, max(1, every)))
    last = count - 1
    if last not in indices:
        if len(indices) > 1 and last - indices[-1] <= 1:
            indices.pop()
        indices.append(last)
    return tuple(indices)


def _chart_model_labels(names, font, width):
    """Keep provider identity and model suffixes without changing filter keys."""
    labels = {}
    for name in names:
        provider, _, model = name.partition("/")
        short = name
        if provider.casefold() == "chatgpt-web" and model:
            short = "Web · " + model.removeprefix("gpt-")
        label = _middle_ellipsis(short, font, width)
        if label in labels.values():
            for number in range(2, len(labels) + 2):
                suffix = f" #{number}"
                label = _middle_ellipsis(short, font, width - font.measure(suffix)) + suffix
                if label not in labels.values():
                    break
        labels[name] = label
    return labels


def _middle_ellipsis(text, font, max_width):
    """Trim a long model name from its middle so identifying suffixes survive."""
    text = str(text)
    if font.measure(text) <= max_width:
        return text
    if max_width <= font.measure("…"):
        return "…"
    left = right = 1
    candidate = text[:left] + "…" + text[-right:]
    if font.measure(candidate) > max_width:
        return "…"
    while font.measure(candidate) <= max_width:
        grew = False
        if left + right < len(text):
            trial = text[:left] + "…" + text[-(right + 1):]
            if font.measure(trial) <= max_width:
                right += 1
                candidate = trial
                grew = True
        if left + right < len(text):
            trial = text[:left + 1] + "…" + text[-right:]
            if font.measure(trial) <= max_width:
                left += 1
                candidate = trial
                grew = True
        if not grew:
            break
    return candidate


def _format_duration(milliseconds):
    if milliseconds is None:
        return "—"
    seconds = _number(milliseconds) / 1000
    if seconds < 60:
        return f"{seconds:.1f} 秒"
    minutes, remainder = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes} 分 {remainder:02d} 秒"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时 {minutes:02d} 分"


def _compact_count(value):
    return compact_chart(value)


def _dim_color(color, background=CARD, strength=0.28):
    """Blend a chart color into the card background for inactive bars."""
    try:
        foreground_rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        background_rgb = tuple(int(background[index:index + 2], 16) for index in (1, 3, 5))
    except (TypeError, ValueError, IndexError):
        return TRACK
    mixed = tuple(
        round(base + (foreground - base) * strength)
        for foreground, base in zip(foreground_rgb, background_rgb)
    )
    return "#" + "".join(f"{channel:02x}" for channel in mixed)


def _rounded_rect(canvas, x1, y1, x2, y2, radius, **options):
    radius = min(radius, max(1, (x2 - x1) / 2), max(1, (y2 - y1) / 2))
    points = (
        x1 + radius, y1, x2 - radius, y1, x2, y1,
        x2, y1 + radius, x2, y2 - radius, x2, y2,
        x2 - radius, y2, x1 + radius, y2, x1, y2,
        x1, y2 - radius, x1, y1 + radius, x1, y1,
    )
    return canvas.create_polygon(points, smooth=True, splinesteps=12, **options)


def _account_choice_pairs(rows, local_account_keys, current):
    """Return masked, unambiguous labels for current, local, unknown, and all views."""
    valid = re.compile(r"^[0-9a-fA-F]{16}$")
    keys = {row.get("account_key") for row in rows or ()
            if isinstance(row.get("account_key"), str) and valid.fullmatch(row["account_key"])}
    keys.update(key for key in (local_account_keys or ())
                if isinstance(key, str) and valid.fullmatch(key))
    current = current if isinstance(current, str) and valid.fullmatch(current) else ""
    if current:
        keys.add(current)
    ordered = ([current] if current else [])
    ordered.extend(sorted(key for key in keys if key and key != current))
    ordered.extend(("", "*"))
    account_keys = [key for key in ordered if key not in ("", "*")]
    suffixes = {}
    for key in account_keys:
        size = 4
        while size < len(key) and any(
            other != key and other[-size:] == key[-size:] for other in account_keys
        ):
            size += 1
        suffixes[key] = key[-size:]
    pairs = []
    for key in ordered:
        label = ("本机全部" if key == "*" else
                 "未归属" if key == "" else
                 f"当前账号 · …{suffixes[key]}" if key == current else
                 f"账号 · …{suffixes[key]}")
        pairs.append((label, key))
    return pairs


def _filter_wrap_required(width):
    return int(width or 0) <= 1024


def _account_snapshot_ready(previously_ready, loading):
    """Publish only complete loader snapshots; keep the last view during refresh."""
    return not bool(loading)


_CSV_USAGE_FIELDS = (
    "ts", "model", "role", "input", "cached", "output", "reasoning", "total",
    "duration_ms", "first_ms", "usage_status",
)


def _raw_csv_usage_rows(rows):
    """Strip ownership and identifying metadata before calling the shared exporter."""
    return [{field: row.get(field) for field in _CSV_USAGE_FIELDS} for row in rows]


def _account_export_ready(ready, loading, owners, selected_key):
    valid_key = (selected_key in ("", "*") or
                 isinstance(selected_key, str) and
                 bool(re.fullmatch(r"[0-9a-fA-F]{16}", selected_key)))
    return bool(ready and not loading and owners is not None and valid_key)


def _selected_export_rows(
    all_rows, selected_key, *, since, until, model, source, parents,
    active_day=None, merge_children=True, search="",
):
    """Return rows for the selected account scope and the dashboard's active filters."""
    if selected_key not in ("", "*") and not re.fullmatch(
        r"[0-9a-fA-F]{16}", str(selected_key or "")
    ):
        return []
    rows = select_usage(all_rows, selected_key)
    rows = filter_rows(
        rows, since=since, until=until, model=model, source=source, parents=parents
    )
    if active_day:
        rows = [row for row in rows if local_day(row.get("ts")) == active_day]
    sessions = group_sessions(rows, parents, merge_children=merge_children)
    query = str(search or "").strip().casefold()
    if query:
        def searchable(session):
            fields = (
                session["title"], session["role"], session["model_label"],
                session.get("thread_id") or "", session.get("parent_thread_id") or "",
                " ".join(session["thread_ids"]), " ".join(session["models"]),
                " ".join(str(row.get("turn") or row.get("turn_id") or "")
                         for row in session["rows"]),
            )
            return query in " ".join(fields).casefold()
        sessions = [session for session in sessions if searchable(session)]
    return [dict(row) for session in sessions for row in session["rows"]]


def _machine_rankings(rows, parents, current, *, merge_children=True):
    """Rank all locally measured turns, independent of account/date/model filters."""
    sessions = group_sessions(rows, parents, merge_children=merge_children)
    sessions.sort(key=lambda item: (-item["total"], -item["latest_ts"], item["key"]))
    # Resolve account-label suffix collisions without displaying any extra
    # account hash digits (not even in a rare full-suffix collision).
    account_keys = {row.get("account_key") for session in sessions for row in session["rows"]
                    if row.get("account_key")}
    suffix_keys = {}
    for key in sorted(account_keys):
        suffix_keys.setdefault(key[-4:], []).append(key)
    labels = {key: f"{account_label(key, current)} ({index})" if len(keys) > 1
              else account_label(key, current)
              for keys in suffix_keys.values() for index, key in enumerate(keys, 1)}
    labels[""] = account_label("", current)
    overall = sum(session["total"] for session in sessions)
    for session in sessions:
        keys = {row.get("account_key") or "" for row in session["rows"]}
        attributed = sorted(keys - {""})
        if len(attributed) <= 1:
            owner = labels[attributed[0] if attributed else ""]
        else:
            owner = f"{len(attributed)} 个账号"
        if attributed and "" in keys:
            owner += " + 未归属"
        session["account_label"] = owner
        session["share"] = session["total"] / overall if overall else 0

    account_rows = _account_share_rows(
        [row for session in sessions for row in session["rows"]], current
    )
    for row in account_rows:
        row["account_label"] = labels[row["account_key"]]
    ranked = [row for row in account_rows if row["account_key"]]
    unattributed = next((row for row in account_rows if not row["account_key"]), None)
    current_rank = next((
        index for index, row in enumerate(ranked, 1)
        if current and row["account_key"] == current
    ), None)
    return sessions, ranked, unattributed, current_rank, overall


def _account_share_rows(rows, current):
    ranking = stats_ranking(rows, current)
    total = sum(item["total"] for item in ranking)
    for item in ranking:
        item["share"] = item["total"] / total if total else 0
    return ranking


class _CardsPage:
    def __init__(self, parent, store, open_quota=None, open_export=None):
        self.store = store
        self.open_quota = open_quota
        self.open_export = open_export
        self.page = tk.Frame(parent, bg=BG, width=810, height=430)
        self.page.pack(fill="both", expand=True)
        self.page.pack_propagate(False)

        self.rows = []
        self.all_rows = []
        self.account_loader = AccountLoader(remember_owners=getattr(store, "remember_usage_owners", None))
        self.account_key = "*"
        self.current_account = ""
        self._follows_current_account = False
        self.account_choices = {}
        self.local_account_keys = set()
        self._account_ready = False
        self._account_loading_seen = False
        self._machine_ranking_open = False
        self._machine_ranking_page = 0
        self._machine_ranking_key = None
        self._machine_ranking_cache = None
        self.sessions = []
        self.parents = {}
        self._data_revision = 0
        self._session_cache_key = None
        self._session_cache = None
        self._conversation_price_key = None
        self._conversation_prices = {}
        self._chart_signature = None
        self.history_rows = []
        self.quota = None
        self.usage_signature = None
        self.quota_signature = None
        self.refresh_note = ""
        self.limit = INITIAL_CARD_COUNT
        self.open_details = set()
        self.detail_limits = {}
        self.search_after = None
        self.active_day = None
        self.daily_data = []
        self.daily_series = []
        self.model_data = []
        self.daily_hitboxes = []
        self.daily_bar_items = {}
        self.daily_model_items = {}
        self._daily_range_seen = None
        self._daily_follow_latest = True
        self._daily_wheel_remainder = 0
        self._daily_hover_day = None
        self._daily_hover_refresh_after = None
        self._daily_tooltip_view = None
        self.model_hitboxes = []
        self.range_hitboxes = []
        self.daily_color_map = {}
        self.daily_model_totals = {}
        self.composition_usage = None
        self._suspend_filters = False
        self._card_render_generation = 0
        self._scroll_restore_after = None
        self.load_more_button = None

        self.range_var = tk.StringVar(master=self.page, value="近 30 天")
        self.model_var = tk.StringVar(master=self.page, value="全部模型")
        self.source_var = tk.StringVar(master=self.page, value="全部来源")
        self.sort_var = tk.StringVar(master=self.page, value="消耗最多")
        self.agent_var = tk.StringVar(master=self.page, value="合并子代理")
        self.search_var = tk.StringVar(master=self.page, value="")
        self.range_from_var = tk.StringVar(master=self.page, value="")
        self.range_to_var = tk.StringVar(master=self.page, value="")
        self.range_error_var = tk.StringVar(master=self.page, value="")
        self.selection_var = tk.StringVar(master=self.page, value="")
        self.daily_coverage_var = tk.StringVar(master=self.page, value="数据覆盖暂无记录")
        self.list_meta_var = tk.StringVar(master=self.page, value="等待读取")
        self.status_var = tk.StringVar(master=self.page, value="正在读取本地用量记录…")

        self._snapshot_queue = SimpleQueue()
        self._snapshot_stop = Event()
        self._snapshot_running = self._snapshot_pending = False
        self._snapshot_ready = False
        self._last_good_snapshot = None
        self._snapshot_poll = self._busy_hint = None
        self._variable_traces = []
        self._wheel_bindings = []
        self._build()
        self._build_load_state()

    def _build(self):
        self.scroll = tk.Canvas(self.page, bg=BG, highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(self.page, orient="vertical", command=self.scroll.yview)
        self.page.grid_propagate(False)
        self.page.grid_rowconfigure(0,weight=1)
        self.page.grid_columnconfigure(0,weight=1)
        self.scroll.grid(row=0,column=0,sticky="nsew")
        self.content = dashboard_body(self.scroll, BG)
        self.form_view=FrameViewport(self.scroll,self.content,scrollbar)
        self.scroll.bind("<Configure>",lambda _e:self._schedule_daily_hover_refresh(),add="+")
        self._wheel_scope = self.page.winfo_toplevel()
        for sequence, callback in (("<MouseWheel>", self._mousewheel),
                                   ("<Button-4>", self._mousewheel_linux),
                                   ("<Button-5>", self._mousewheel_linux)):
            self._wheel_bindings.append((sequence, self._wheel_scope.bind(sequence, callback, add="+")))

        self._build_heading()
        self._build_filters()
        self._build_account_filter()
        self._build_summary()
        self._build_machine_ranking()
        self._build_secondary_filters()
        self._build_quota_cards()
        self._build_charts()
        self._build_sessions()

    def _help_button(self, owner, title, body, background):
        from .hover_help import help_badge
        return help_badge(owner,title,body,background=background)

    def _build_heading(self):
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x", padx=16, pady=(8, 5))
        tk.Label(row, text="用量范围", bg=BG, fg=FG,
                 font=typefont("section"), anchor="w").pack(side="left")
        self._help_button(row, "用量范围",
            "只要本机记下了可核对的用量，失败或中断也计入。缓存属于输入，推理属于输出，不重复相加。"
            "Token 数不等于订阅额度扣减；额度卡片始终显示当前登录账号。", BG).pack(side="left", padx=(3, 0))

    def _build_quota_cards(self):
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 8))
        heading = tk.Frame(row, bg=BG)
        heading.pack(fill="x", pady=(0, 4))
        tk.Label(heading, text="当前账号额度", bg=BG, fg=FG,
                 font=typefont("section")).pack(side="left")
        self.quota_history_label = tk.Label(heading, text="暂无历史采样", bg=BG,
                                            fg=MUTED, font=typefont("caption"))
        self.quota_history_label.pack(side="left", padx=(8, 0))
        if callable(self.open_quota):
            tk.Button(heading, text="额度历史 ↗", command=lambda: self._navigate(self.open_quota),
                      bg=BG, fg=BLUE, activebackground=CARD, activeforeground=FG,
                      relief="flat", font=typefont("caption"), cursor="hand2").pack(side="right")
        tiles = tk.Frame(row, bg=BG)
        tiles.pack(fill="x")
        tiles.grid_columnconfigure(0, weight=1, uniform="quota")
        tiles.grid_columnconfigure(1, weight=1, uniform="quota")
        self.quota_widgets = {}
        for column, (key, title, reset_key) in enumerate((
            ("five_used", "五小时额度", "five_reset"),
            ("week_used", "每周额度", "week_reset"),
        )):
            tile = tk.Frame(tiles, bg=CARD, highlightbackground=BORDER,
                            highlightthickness=1, padx=10, pady=5)
            tile.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 6, 0))
            heading = tk.Frame(tile, bg=CARD)
            heading.pack(fill="x")
            tk.Label(heading, text=f"{title} · 剩余", bg=CARD, fg=LABEL_INK,
                     font=typefont("label"), anchor="w").pack(side="left")
            value = tk.Label(heading, text="待核实", bg=CARD, fg=FG,
                             font=(FONT, 12, "bold"), anchor="e")
            value.pack(side="right", anchor="e")
            progress = tk.Canvas(tile, bg=TRACK, height=5, highlightthickness=0, bd=0)
            progress.pack(fill="x")
            self._redraw_on_resize(progress, lambda item=key: self._draw_quota_progress(item))
            note = tk.Label(tile, text="当前剩余", bg=CARD, fg=TIME_INK,
                            font=typefont("caption"), anchor="w")
            note.pack(fill="x", pady=(2, 0))
            self.quota_widgets[key] = {
                "reset_key": reset_key,
                "value": value,
                "progress": progress,
                "note": note,
                "remaining": None,
            }

    def _build_summary(self):
        row = tk.Frame(self.content, bg=BORDER, highlightbackground=BORDER, highlightthickness=1)
        row.pack(fill="x", padx=16, pady=(0, 8))
        self.summary_values = {}
        self.price_value = tk.StringVar(master=row, value="暂无记录")
        self.price_report = pricing.summarize_prices(())
        items = (
            ("total", "Token 总量"),
            ("price", "费用"),
            ("sessions", "会话数"),
            ("rounds", "轮次"),
            ("cache", "缓存命中率"),
            ("export", "数据操作"),
        )
        tiles = []
        for key, label in items:
            tile = tk.Frame(row, bg=CARD, padx=10, pady=7)
            tiles.append(tile)
            heading = tk.Frame(tile, bg=CARD)
            heading.pack(fill="x")
            tk.Label(heading, text=label, bg=CARD, fg=LABEL_INK,
                     font=typefont("label"), anchor="w").pack(side="left")
            if key == "price":
                self.price_help_button = self._help_button(heading,"费用是估算",
                    "按公开 API 单价折算，不是订阅账单。点「明细」查看计价口径与模型拆分。",CARD)
                self.price_help_button.pack(side="left", padx=(3, 0))
                self.price_details_button=tk.Button(heading,text="明细 ›",bg=CARD,fg=BLUE,bd=0,padx=5,pady=1,
                    activebackground=BORDER,activeforeground=FG,relief="flat",cursor="hand2",
                    font=typefont("label"),takefocus=True,command=self._show_prices)
                self.price_details_button.pack(side="right")
                value = tk.Label(tile, textvariable=self.price_value, bg=CARD, fg=FG,
                                 font=(FONT, 12, "bold"), anchor="w", justify="left")
                value.pack(fill="x", pady=(3, 0))
                tile.bind("<Configure>", lambda e, v=value: v.configure(wraplength=max(60, e.width - 20)))
                continue
            if key == "export":
                if callable(self.open_export):
                    self._help_button(heading,"导出范围",
                        "更多统计可查看全部账号；只导出当前范围，请用「导出当前筛选」。", CARD).pack(side="left", padx=(3, 0))
                    tk.Button(
                        tile, text="更多统计与导出 ↗", command=self._open_legacy_export,
                        bg=CARD, fg=BLUE, activebackground=BORDER, activeforeground=FG,
                        relief="flat", font=(FONT, 10, "bold"), anchor="w", padx=0,
                        cursor="hand2",
                    ).pack(fill="x", pady=(4, 0))
                else:
                    tk.Label(tile, text="使用上方导出", bg=CARD, fg=MUTED,
                             font=typefont("caption"), anchor="w").pack(fill="x", pady=(4, 0))
                continue
            value = tk.Label(tile, text="—", bg=CARD, fg=FG,
                             font=typefont("value"), anchor="w")
            value.pack(fill="x", pady=(2, 0))
            self.summary_values[key] = value
            if key == "total":
                _bind_exact_tokens(value, row, lambda: [
                    ("Token 总量", (self.composition_usage or {}).get("total")),
                ])
        active_columns = None

        def layout(event=None):
            nonlocal active_columns
            columns = 3 if event is None or event.width < 965 else 6
            if columns == active_columns:
                return
            active_columns = columns
            for i in range(6):
                row.grid_columnconfigure(i, weight=(2 if i == 1 else 1) if i < columns else 0,
                                         uniform="summary" if i < columns else "")
            for i, tile in enumerate(tiles):
                tile.grid(row=i // columns, column=i % columns, sticky="nsew",
                          padx=(0, 1 if i % columns < columns - 1 else 0),
                          pady=(0, 1 if i // columns < (len(tiles) - 1) // columns else 0))

        row.bind("<Configure>", layout)
        layout()

    def _show_prices(self):
        from .price_details_ui import open_price_details
        return open_price_details(self.page, self.price_report)

    def _make_combo(self, parent, label, variable, values, width):
        tk.Label(parent, text=label, bg=BG, fg=MUTED,
                 font=typefont("caption")).pack(side="left", padx=(0, 5))
        combo = ttk.Combobox(parent, textvariable=variable, values=values,
                             state="readonly", width=width)
        combo.pack(side="left", padx=(0, 12))
        self._bind_filter_wheel(combo)
        return combo

    def _build_filters(self):
        first = tk.Frame(self.content, bg=BG)
        first.pack(fill="x", padx=16, pady=(0, 6))
        tk.Label(first, text="日期", bg=BG, fg=MUTED,
                 font=typefont("caption")).pack(side="left", padx=(0, 7))
        self.range_canvas = tk.Canvas(first, bg=BG, width=318, height=34,
                                      highlightthickness=0, bd=0, cursor="hand2")
        self.range_canvas.pack(side="left", padx=(0, 12))
        self._redraw_on_resize(self.range_canvas, self._draw_range_control)
        self.range_canvas.bind("<Button-1>", self._range_clicked)

        date_box = tk.Frame(first, bg=BG)
        date_box.pack(side="left", fill="x", expand=True)
        tk.Label(date_box, text="起", bg=BG, fg=MUTED,
                 font=typefont("caption")).pack(side="left", padx=(0, 4))
        self.range_from_entry = tk.Entry(
            date_box, textvariable=self.range_from_var, bg=CARD, fg=FG,
            insertbackground=FG, relief="flat", width=10, font=typefont("caption"),
        )
        self.range_from_entry.pack(side="left", ipady=4, padx=(0, 7))
        tk.Label(date_box, text="至", bg=BG, fg=MUTED,
                 font=typefont("caption")).pack(side="left", padx=(0, 4))
        self.range_to_entry = tk.Entry(
            date_box, textvariable=self.range_to_var, bg=CARD, fg=FG,
            insertbackground=FG, relief="flat", width=10, font=typefont("caption"),
        )
        self.range_to_entry.pack(side="left", ipady=4, padx=(0, 7))
        for entry in (self.range_from_entry, self.range_to_entry):
            entry.configure(highlightthickness=1, highlightbackground=BORDER,
                            highlightcolor=BLUE)
            entry.bind("<Return>", lambda _event: self._apply_custom_range())
        tk.Button(
            date_box, text="应用", command=self._apply_custom_range,
            bg=CARD, fg=BLUE, activebackground=BORDER, activeforeground=FG,
            relief="flat", font=typefont("caption"), padx=9, pady=3, cursor="hand2",
        ).pack(side="left", padx=(0, 7))
        tk.Label(date_box, textvariable=self.range_error_var, bg=BG, fg=ORANGE,
                 font=typefont("caption"), anchor="w").pack(side="left")

        self._trace_write(self.range_var, self._range_changed)

    def _build_account_filter(self):
        row = tk.Frame(self.content, bg=BG)
        row.pack(fill="x", padx=16, pady=(0, 7))
        self.account_filter_row = row
        selector = tk.Frame(row, bg=BG)
        self.account_selector_row = selector
        self._account_filter_wrapped = None
        tk.Label(selector, text="统计账号", bg=BG, fg=MUTED,
                 font=typefont("label")).pack(side="left", padx=(0, 8))
        self.account_var = tk.StringVar(master=self.page, value="本机全部")
        self.account_box = ttk.Combobox(
            selector, textvariable=self.account_var,
            values=("本机全部",), state="readonly", width=28,
        )
        self.account_box.pack(side="left", fill="x", expand=True)
        self.account_box.bind("<<ComboboxSelected>>", self._account_changed)
        self._bind_filter_wheel(self.account_box)
        actions = tk.Frame(row, bg=BG)
        self.account_actions_row = actions

        self.machine_ranking_button = tk.Button(
            actions, text="本机总榜", command=self._toggle_machine_ranking,
            bg=CARD, fg=BLUE, activebackground=BORDER, activeforeground=FG,
            relief="flat", font=typefont("caption"), padx=10, pady=4, cursor="hand2",
        )
        self.machine_ranking_button.pack(side="left")
        self.current_csv_button = tk.Button(
            actions, text="导出当前筛选", command=self._export_selected_csv,
            bg=CARD, fg=BLUE, activebackground=BORDER, activeforeground=FG,
            relief="flat", font=typefont("caption"), padx=10, pady=4, cursor="hand2",
            state="disabled",
        )
        self.current_csv_button.pack(side="left", padx=(8, 0))
        self.account_status_var = tk.StringVar(master=self.page, value="")
        self.account_status_label = tk.Label(
            actions, textvariable=self.account_status_var, bg=BG, fg=MUTED,
            font=typefont("caption"), anchor="w", justify="left", wraplength=350,
        )
        self.account_status_label.pack(side="left", padx=(10, 0))
        row.bind("<Configure>", self._account_filter_layout, add="+")
        self._account_filter_layout()

    def _account_filter_layout(self, event=None):
        width = event.width if event is not None else self.account_filter_row.winfo_width()
        wrapped = _filter_wrap_required(width)
        if wrapped != self._account_filter_wrapped:
            self.account_selector_row.pack_forget()
            self.account_actions_row.pack_forget()
            if wrapped:
                self.account_selector_row.pack(fill="x")
                self.account_actions_row.pack(fill="x", pady=(4, 0))
            else:
                self.account_selector_row.pack(side="left", fill="x", expand=True, anchor="nw")
                self.account_actions_row.pack(side="right", fill="x", anchor="ne")
            self._account_filter_wrapped = wrapped
        self.account_status_label.configure(
            wraplength=max(140, min(400, width - (16 if wrapped else 500)))
        )
    def _build_machine_ranking(self):
        self.machine_ranking = tk.Frame(
            self.content, bg=CARD, highlightbackground=BORDER, highlightthickness=1
        )

    def _open_legacy_export(self):
        if callable(self.open_export):
            self._navigate(self.open_export)

    def _export_selected_csv(self):
        owners, _extras, loading, _version = self.account_loader.snapshot()
        if getattr(self,"_snapshot_running",False) or getattr(self,"load_state","ready")!="ready":
            self.status_var.set("正在核对本机用量，读取完成后可导出。")
            return
        if not _account_export_ready(
            self._account_ready, loading, owners, self.account_key
        ):
            self.status_var.set("账号归属尚未就绪，当前不能导出。")
            return
        try:
            since, until = range_bounds(
                self.range_var.get(),
                start_date=self.range_from_var.get(),
                end_date=self.range_to_var.get(),
                now=getattr(self, "_range_now", None),
            )
            rows = _selected_export_rows(
                self.all_rows, self.account_key,
                since=since, until=until,
                model=self.model_var.get(), source=self.source_var.get(),
                parents=self.parents, active_day=self.active_day,
                merge_children=self.agent_var.get() == "合并子代理",
                search=self.search_var.get(),
            )
        except ValueError:
            messagebox.showerror("导出未完成", "请先修正日期范围。", parent=self.page)
            return
        if not rows:
            messagebox.showinfo("当前筛选无记录", "没有符合所选账号、日期和筛选条件的轮次。",
                                parent=self.page)
            return
        path = filedialog.asksaveasfilename(
            parent=self.page, title="导出当前筛选用量 CSV",
            defaultextension=".csv", filetypes=[("CSV 文件", "*.csv")],
            initialfile=datetime.now().strftime("CCC-current-usage-%Y%m%d-%H%M%S.csv"),
        )
        if not path:
            return
        try:
            from .usage_csv import export as export_usage_csv
            count = export_usage_csv(path, _raw_csv_usage_rows(rows), [])
        except FileExistsError:
            messagebox.showwarning("文件已存在", "为避免覆盖，请选择新的文件名。",
                                   parent=self.page)
        except Exception as exc:
            messagebox.showerror("导出未完成", type(exc).__name__, parent=self.page)
        else:
            messagebox.showinfo(
                "导出完成", f"已导出 {count} 轮当前筛选结果；CSV 不含账号标识、会话标题或路径。",
                parent=self.page,
            )

    def _rebuild_account_filters(self):
        """Rebuild model and source choices for the currently selected account scope."""
        model_values = ("全部模型", *sorted({
            str(row.get("model") or "未知模型") for row in self.rows
        }))
        source_values = ("全部来源", *sorted({
            _source_of(row, self.parents) for row in self.rows
        }))
        previous = self._suspend_filters
        self._suspend_filters = True
        try:
            self.model_box.configure(values=model_values)
            if self.model_var.get() not in model_values:
                self.model_var.set("全部模型")
            self.source_box.configure(values=source_values)
            if self.source_var.get() not in source_values:
                self.source_var.set("全部来源")
        finally:
            self._suspend_filters = previous
    def _account_changed(self, _event=None):
        key = self.account_choices.get(self.account_var.get())
        if key is None or key == self.account_key:
            return
        self.account_key = key
        self._follows_current_account = bool(key and key == self.current_account)
        self.rows = select_usage(self.all_rows, key)
        self._rebuild_account_filters()
        self._data_revision += 1
        self._session_cache_key = None
        self._chart_signature = None
        self.render(reset=True)

    def _update_account_choices(self):
        pairs = _account_choice_pairs(
            self.all_rows, self.local_account_keys, self.current_account
        )
        self.account_choices = dict(pairs)
        self.account_box.configure(values=tuple(label for label, _key in pairs))
        ordered = [key for _label, key in pairs]
        if self._follows_current_account:
            self.account_key = self.current_account or ""
        elif self.account_key not in ordered:
            self.account_key = "*"
            self._follows_current_account = False
        selected_label = next(label for label, key in pairs if key == self.account_key)
        self.account_var.set(selected_label)
        selected = select_usage(self.all_rows, self.account_key)
        changed = selected != self.rows
        self.rows = selected
        if changed:
            self._data_revision += 1
            self._session_cache_key = None
            self._chart_signature = None
        self.account_status_var.set(
            "归属读取中，暂用已缓存结果" if self._account_loading_seen
            else ""
        )
        if self._machine_ranking_open:
            self._render_machine_ranking()

    def _toggle_machine_ranking(self):
        self._machine_ranking_open = not self._machine_ranking_open
        if self._machine_ranking_open:
            self.machine_ranking_button.configure(text="收起本机总榜")
            self._render_machine_ranking()
            self.machine_ranking.pack(fill="x", padx=16, pady=(0, 8),
                                      before=self.filter_second)
        else:
            self.machine_ranking_button.configure(text="本机总榜")
            self.machine_ranking.pack_forget()

    def _page_machine_ranking(self, step):
        self._machine_ranking_page += step
        self._render_machine_ranking()

    def _rank_line(self, parent, rank, title, subtitle, amount, share, *, current=False):
        bg = PANEL if current else CARD
        row = tk.Frame(parent, bg=bg, highlightbackground=BORDER, highlightthickness=1)
        row.pack(fill="x", padx=12, pady=(0, 4))
        accent = GREEN if current else BLUE
        rank_label = tk.Label(row, text=rank, bg=bg, fg=accent, width=4,
                              font=typefont("label"), anchor="n")
        rank_label.grid(row=0, column=0, rowspan=2, sticky="ns", pady=6)
        title_label = tk.Label(row, text=title, bg=bg, fg=FG, justify="left",
                               font=typefont("label"), anchor="w")
        title_label.grid(row=0, column=1, sticky="ew", pady=(6, 0))
        sub_label = tk.Label(row, text=subtitle, bg=bg, fg=MUTED, justify="left",
                             font=typefont("caption"), anchor="w")
        sub_label.grid(row=1, column=1, sticky="ew", pady=(0, 6))
        metric = tk.Label(row, text=f"{_format_count(amount)} Token",
                          bg=bg, fg=FG, font=typefont("label"), anchor="e")
        metric.grid(row=0, column=2, sticky="e", padx=8, pady=(6, 0))
        _bind_exact_tokens(metric, self.page, lambda: [(title, amount)])
        tk.Label(row, text=f"{share:.1%} 本机份额", bg=bg, fg=MUTED,
                 font=typefont("caption"), anchor="e").grid(row=1, column=2, sticky="e", padx=8, pady=(0, 6))
        row.grid_columnconfigure(1, weight=1)

        def wrap(event):
            space = max(80, event.width - metric.winfo_reqwidth() - rank_label.winfo_reqwidth() - 24)
            for label in (title_label, sub_label):
                if int(label.cget("wraplength")) != space:
                    label.configure(wraplength=space)

        row.bind("<Configure>", wrap)
        track = tk.Canvas(row, height=3, width=1, bg=TRACK, bd=0, highlightthickness=0)
        track.grid(row=2, column=0, columnspan=3, sticky="ew")

        def measure(event):
            track.delete("share")
            if share > 0:
                track.create_rectangle(0, 0, max(1, event.width * share), 3,
                                       fill=accent, outline="", tags="share")

        track.bind("<Configure>", measure)

    def _render_machine_ranking(self):
        merge = self.agent_var.get() == "合并子代理"
        key = (id(self.all_rows), id(self.parents), self.current_account, merge)
        if key != self._machine_ranking_key:
            self._machine_ranking_cache = _machine_rankings(
                self.all_rows, self.parents, self.current_account, merge_children=merge
            )
            self._machine_ranking_key = key
        sessions, accounts, unattributed, current_rank, overall = self._machine_ranking_cache

        for widget in self.machine_ranking.winfo_children():
            widget.destroy()
        panel = self.machine_ranking
        tk.Label(panel, text="本机 Token 总榜 · 全部历史", bg=CARD, fg=FG,
                 font=(FONT, 11, "bold"), anchor="w").pack(fill="x", padx=12, pady=(8, 2))
        group = "合并子代理" if merge else "子代理独立"
        line = f"{len(sessions):,} 个会话  ·  {_format_count(overall)} Token  ·  {group}"
        total_label = tk.Label(panel, text=line, bg=CARD, fg=BLUE, font=typefont("caption"), anchor="w")
        total_label.pack(fill="x", padx=12)
        _bind_exact_tokens(total_label, self.page, lambda: [("本机 Token 总量", overall)])
        tk.Label(panel, text="统计不受筛选影响，包含全部账号及未归属记录。双击 Token 可查看精确数。",
                 bg=CARD, fg=MUTED, font=typefont("caption"), anchor="w",
                 wraplength=360, justify="left").pack(fill="x", padx=12, pady=(1, 8))

        if not sessions:
            tk.Label(panel, text="暂无本机会话计量记录",
                     bg=CARD, fg=MUTED, font=typefont("caption"), anchor="w").pack(fill="x", padx=12, pady=(0, 8))
            return

        pages = max(1, (len(sessions) + RANK_PAGE_SIZE - 1) // RANK_PAGE_SIZE)
        self._machine_ranking_page = min(pages - 1, max(0, self._machine_ranking_page))
        start = self._machine_ranking_page * RANK_PAGE_SIZE
        end = min(len(sessions), start + RANK_PAGE_SIZE)
        tk.Label(panel, text=f"会话排名  ·  {start + 1:,}–{end:,} / {len(sessions):,}",
                 bg=CARD, fg=FG, font=typefont("label"), anchor="w").pack(fill="x", padx=12, pady=(0, 3))
        for index, session in enumerate(sessions[start:end], start + 1):
            short = f"…{session['short_id']}"
            identity = "" if session["title"].endswith(short) else f"{short}  ·  "
            subtitle = (
                f"{identity}{session['account_label']}  ·  {session['rounds']:,} 轮  ·  "
                f"{_stamp(session['latest_ts'])}"
            )
            self._rank_line(panel, index, session["title"], subtitle, session["total"], session["share"])
        if pages > 1:
            nav = tk.Frame(panel, bg=CARD)
            nav.pack(fill="x", padx=12, pady=(1, 6))
            for label, step, enabled in (
                ("上一页", -1, self._machine_ranking_page > 0),
                ("下一页", 1, self._machine_ranking_page + 1 < pages),
            ):
                tk.Button(nav, text=label, command=lambda change=step: self._page_machine_ranking(change),
                          state="normal" if enabled else "disabled", bg=TRACK, fg=FG,
                          activebackground=BORDER, activeforeground=FG, relief="flat",
                          padx=9, font=typefont("caption")).pack(side="left", padx=(0, 5))

        tk.Label(panel, text="已归属账号排名", bg=CARD, fg=FG,
                 font=typefont("section"), anchor="w").pack(fill="x", padx=12, pady=(7, 3))
        if not current_rank:
            info = "当前账号没有本机用量记录" if self.current_account else "当前账号无法确认，不将未归属记录算作当前账号"
            tk.Label(panel, text=info, bg=CARD, fg=MUTED, font=typefont("caption"),
                     anchor="w").pack(fill="x", padx=12, pady=(0, 4))
        for index, account in enumerate(accounts, 1):
            self._rank_line(panel, index, account["account_label"], f"{account['turns']:,} 轮",
                            account["total"], account["share"], current=index == current_rank)
        if unattributed:
            self._rank_line(panel, "—", "未归属", f"{unattributed['turns']:,} 轮 · 计入本机总额，不参与账号排名",
                            unattributed["total"], unattributed["share"])
        tk.Frame(panel, bg=CARD, height=4).pack()

    def _build_secondary_filters(self):
        second = tk.Frame(self.content, bg=BG)
        second.pack(fill="x", padx=16, pady=(0, 8))
        self.filter_second = second
        self._filter_wrapped = None
        primary = self.filter_primary = tk.Frame(second, bg=BG)
        self.filter_aux = tk.Frame(second, bg=BG)
        self.model_box = self._make_combo(primary, "模型", self.model_var, ("全部模型",), 17)
        self.source_box = self._make_combo(primary, "来源", self.source_var, SOURCES, 9)
        tk.Label(primary, text="搜索", bg=BG, fg=MUTED,
                 font=typefont("caption")).pack(side="left", padx=(0, 5))
        self.search_entry = tk.Entry(
            primary, textvariable=self.search_var, bg=CARD, fg=FG,
            insertbackground=FG, relief="flat", font=typefont("caption"),
        )
        self.search_entry.pack(side="left", fill="x", expand=True, ipady=4, padx=(0, 9))
        self.search_entry.configure(highlightthickness=1, highlightbackground=BORDER,
                                    highlightcolor=BLUE)
        self._make_combo(self.filter_aux, "排序", self.sort_var, tuple(SORTS), 9)
        self._make_combo(self.filter_aux, "子代理", self.agent_var, AGENT_MODES, 11)
        tk.Button(self.filter_aux, text="清除条件", command=self._clear_filters,
                  bg=CARD, fg=BLUE, activebackground=BORDER, activeforeground=FG,
                  relief="flat", font=typefont("caption"), padx=8, pady=3,
                  cursor="hand2").pack(side="right")
        tk.Label(self.filter_aux, textvariable=self.selection_var, bg=BG, fg=GREEN,
                 font=typefont("caption"), anchor="e").pack(side="right", padx=(0, 9))
        second.bind("<Configure>", self._secondary_filter_layout, add="+")
        self._secondary_filter_layout()

        self._trace_write(self.search_var, self._search_changed)
        for variable in (self.model_var, self.source_var, self.sort_var, self.agent_var):
            self._trace_write(variable, self._filter_changed)

    def _secondary_filter_layout(self, event=None):
        width = event.width if event is not None else self.filter_second.winfo_width()
        requested = self.filter_primary.winfo_reqwidth() + self.filter_aux.winfo_reqwidth()
        wrapped = _filter_wrap_required(width) or width < requested
        if wrapped == self._filter_wrapped:
            return
        self.filter_primary.pack_forget()
        self.filter_aux.pack_forget()
        if wrapped:
            self.filter_primary.pack(side="top", fill="x")
            self.filter_aux.pack(side="top", fill="x", pady=(5, 0))
        else:
            self.filter_primary.pack(side="left", fill="x", expand=True)
            self.filter_aux.pack(side="right", fill="x")
        self._filter_wrapped = wrapped

    @staticmethod
    def _redraw_on_resize(widget, callback, *, width_only=False):
        previous = None
        def changed(event):
            nonlocal previous
            size = (event.width,) if width_only else (event.width, event.height)
            if size != previous:
                previous = size
                callback()
        widget.bind("<Configure>", changed)

    def _build_charts(self):
        charts = tk.Frame(self.content, bg=BG)
        charts.pack(fill="x", padx=16, pady=(0, 10))
        daily_card = tk.Frame(charts, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        daily_card.pack(fill="x", pady=(0, 8))
        daily_heading = tk.Frame(daily_card, bg=CARD)
        daily_heading.pack(fill="x", padx=10, pady=(8, 0))
        tk.Label(daily_heading, text="每日 Token 用量", bg=CARD, fg=FG,
                 font=typefont("section"), anchor="w").pack(side="left")
        self._help_button(daily_heading,"每日 Token 用量",
            "柱高是本机记录的总用量，含失败和中断轮次中已记录的 Token。悬停看明细，点击日期筛选，再点一次取消。", CARD).pack(side="left", padx=(4, 0))
        tk.Label(daily_card, textvariable=self.daily_coverage_var, bg=CARD, fg=TIME_INK,
                 font=typefont("caption"), anchor="w").pack(fill="x", padx=10, pady=(3, 0))
        self.daily_legend = tk.Canvas(daily_card, bg=CARD, width=1, height=20,
                                      highlightthickness=0, bd=0)
        self.daily_legend.pack(fill="x", padx=10, pady=(5, 4))
        self._redraw_on_resize(self.daily_legend, self._render_daily_legend, width_only=True)
        daily_plot = tk.Frame(daily_card, bg=CARD)
        daily_plot.pack(fill="x", padx=7)
        self.daily_axis = tk.Canvas(daily_plot, bg=CARD, width=1, height=270,
                                    highlightthickness=0, bd=0)
        self.daily_axis.pack(side="left", fill="y")
        self.daily_canvas = tk.Canvas(daily_plot, bg=CARD, width=1, height=270,
                                     highlightthickness=0, bd=0, cursor="hand2")
        self.daily_canvas.pack(side="left", fill="both", expand=True)
        daily_controls = tk.Frame(daily_card, bg=CARD)
        daily_controls.pack(fill="x", padx=10, pady=(0, 7))
        self.daily_latest_button = ttk.Button(
            daily_controls, text="回到最新", command=self._daily_jump_latest)
        self.daily_latest_button.pack(side="right", padx=(7, 0))
        self.daily_scrollbar = ttk.Scrollbar(daily_controls, orient="horizontal",
                                             command=self._daily_xview)
        self.daily_canvas.configure(xscrollcommand=self._daily_scrolled)
        self.daily_scrollbar.pack(side="left", fill="x", expand=True)
        self._redraw_on_resize(self.daily_canvas, self._daily_configured)
        self.daily_canvas.bind("<Shift-MouseWheel>", self._daily_shift_wheel)
        self.daily_canvas.bind("<Shift-Button-4>", self._daily_shift_wheel)
        self.daily_canvas.bind("<Shift-Button-5>", self._daily_shift_wheel)
        self.daily_canvas.bind("<Button-1>", self._daily_clicked)
        self.daily_canvas.bind("<Motion>", self._daily_motion)
        self.daily_canvas.bind("<Enter>", self._daily_motion)
        self.daily_canvas.bind("<Leave>", self._daily_leave)

        composition = tk.Frame(charts, bg=CARD, highlightbackground=BORDER,
                               highlightthickness=1)
        composition.pack(fill="x", pady=(0, 8))
        composition_heading = tk.Frame(composition, bg=CARD)
        composition_heading.pack(fill="x", padx=10, pady=(7, 1))
        tk.Label(composition_heading, text="Token 类型构成", bg=CARD, fg=FG,
                 font=typefont("section"), anchor="w").pack(side="left")
        tk.Label(composition_heading, text="当前筛选范围", bg=CARD, fg=MUTED,
                 font=typefont("caption"), anchor="e").pack(side="right")
        self.composition_canvas = tk.Canvas(composition, bg=CARD, height=18,
                                            highlightthickness=0, bd=0)
        self.composition_canvas.pack(fill="x", padx=10, pady=(3, 4))
        self._redraw_on_resize(self.composition_canvas,
                               lambda: self._draw_composition(self.composition_usage or totals([])))
        self._build_composition_amounts(composition)

        model_card = tk.Frame(charts, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        model_card.pack(fill="x", pady=(0, 8))
        model_heading = tk.Frame(model_card, bg=CARD)
        model_heading.pack(fill="x", padx=10, pady=(8, 0))
        tk.Label(model_heading, text="模型消耗排名", bg=CARD, fg=FG,
                 font=typefont("section"), anchor="w").pack(side="left")
        tk.Label(model_heading, text="点击模型筛选 · 右键查看精确量", bg=CARD, fg=MUTED,
                 font=typefont("caption"), anchor="e").pack(side="right")
        self.model_canvas = tk.Canvas(model_card, bg=CARD, width=1, height=188,
                                     highlightthickness=0, bd=0, cursor="hand2")
        self.model_canvas.pack(fill="x", padx=8, pady=(3, 8))
        self.model_footer = tk.Label(model_card, bg=CARD, fg=MUTED,
                                     font=typefont("caption"), anchor="w")
        self._redraw_on_resize(self.model_canvas, self._draw_models, width_only=True)
        self.model_canvas.bind("<Button-1>", self._model_clicked)
        self.model_canvas.bind("<Button-3>", self._model_exact_clicked)

    def _build_composition_amounts(self, parent):
        amount_row = tk.Frame(parent, bg=CARD)
        amount_row.pack(fill="x", padx=10, pady=(2, 9))
        self.composition_values = {}
        tile_bg = "#1e2429"
        gap, inset, dot_gap = 7, 10, 4
        tiles = []
        for key, label, color in (
            ("non_cached", "非缓存输入", ORANGE),
            ("cached", "缓存读取", BLUE),
            ("output", "输出", GREEN),
        ):
            tile = tk.Frame(amount_row, bg=tile_bg, padx=inset, pady=6,
                            highlightbackground=BORDER, highlightthickness=1)
            tile.grid_columnconfigure(1, weight=1)
            dot = tk.Label(tile, text="●", bg=tile_bg, fg=color, font=typefont("caption"), padx=0)
            dot.grid(row=0, column=0, sticky="w", padx=(0, dot_gap))
            title = tk.Label(tile, text=label, bg=tile_bg, fg=LABEL_INK,
                             font=typefont("label"), padx=0, anchor="w")
            title.grid(row=0, column=1, sticky="w")
            value = tk.Label(tile, text="0", bg=tile_bg, fg=FG,
                             font=(FONT, 14, "bold"), padx=0, anchor="w")
            value.grid(row=1, column=1, sticky="w", pady=(1, 0))
            self.composition_values[key] = value
            _bind_exact_tokens(value, self.page, lambda k=key, name=label: [
                (name, (self.composition_usage or {}).get(k)),
            ])
            tiles.append((tile, dot, title, value))

        active_columns = None

        def layout(_event=None):
            nonlocal active_columns
            # Measure the actual font requests so display scaling and long
            # numbers can reflow before the tiles crowd one another.
            minimum = max(2 * (inset + 1) + dot_gap + dot.winfo_reqwidth()
                          + max(title.winfo_reqwidth(), value.winfo_reqwidth())
                          for _, dot, title, value in tiles)
            columns = max(1, min(len(tiles), (amount_row.winfo_width() + gap) // (minimum + gap)))
            if columns == active_columns:
                return
            active_columns = columns
            for column in range(len(tiles)):
                amount_row.grid_columnconfigure(column, weight=int(column < columns),
                                               uniform="composition" if column < columns else "")
            for i, (tile, _, _, _) in enumerate(tiles):
                row, column = divmod(i, columns)
                span = columns - column if i == len(tiles) - 1 else 1
                tile.grid(row=row, column=column, columnspan=span, sticky="nsew",
                          padx=(0, gap if column + span < columns else 0),
                          pady=(0, gap if row < (len(tiles) - 1) // columns else 0))

        amount_row.bind("<Configure>", layout)
        for _, _, _, value in tiles:
            value.bind("<Configure>", layout, add="+")
        layout()

    def _build_sessions(self):
        heading = tk.Frame(self.content, bg=BG)
        heading.pack(fill="x", padx=16, pady=(0, 6))
        tk.Label(heading, text="会话明细", bg=BG, fg=FG,
                 font=typefont("section"), anchor="w").pack(side="left")
        tk.Label(heading, textvariable=self.list_meta_var, bg=BG, fg=MUTED,
                 font=typefont("caption"), anchor="e").pack(side="right")
        self.cards_frame = dashboard_body(self.content, BG)
        self.cards_frame.pack(fill="x", padx=16)
        self.status = tk.Label(self.content, textvariable=self.status_var,
                               bg=BG, fg=MUTED, font=typefont("caption"), anchor="w")
        self.status.pack(fill="x", padx=17, pady=(7, 12))

    def _update_scrollregion(self, _event=None):
        self.form_view.refresh()

    def _trace_write(self, variable, callback):
        self._variable_traces.append((variable, variable.trace_add("write", callback)))

    def _cancel_after(self, attribute):
        after_id = getattr(self, attribute, None)
        if after_id is None:
            return
        setattr(self, attribute, None)
        try:
            self.page.after_cancel(after_id)
        except tk.TclError:
            pass

    def _cancel_card_render(self):
        self._card_render_generation += 1
        self._cancel_after("_scroll_restore_after")
        return self._card_render_generation

    def _render_card_batch(self, sessions, *, base_count=0, row_count=None):
        if not self.page.winfo_exists() or not self.cards_frame.winfo_exists():
            return
        for session in sessions:
            self._card(session)
        shown = base_count + len(sessions)
        if row_count is None:
            row_count = sum(session["rounds"] for session in self.sessions)
        self.list_meta_var.set(
            f"{len(self.sessions):,} 个会话 · {row_count:,} 轮 · {shown:,} 个已显示"
        )
        if shown < len(self.sessions):
            self._add_load_more_button()

    def _add_load_more_button(self):
        remaining = len(self.sessions) - self.limit
        if remaining <= 0:
            return
        self.load_more_button = tk.Button(
            self.cards_frame, text=f"加载更多会话（剩余 {remaining:,}）",
            command=self._load_more, bg=CARD, fg=BLUE,
            activebackground=BORDER, activeforeground=FG,
            relief="flat", font=typefont("caption"), pady=8,
            cursor="hand2",
        )
        self.load_more_button.pack(fill="x", pady=(0, 8))

    def _schedule_scroll_restore(self, generation, y_position):
        self._cancel_after("_scroll_restore_after")
        try:
            self._scroll_restore_after = self.page.after_idle(
                lambda current=generation, position=y_position:
                self._restore_scroll_position(current, position)
            )
        except tk.TclError:
            self._scroll_restore_after = None

    def _restore_scroll_position(self, generation, y_position):
        self._scroll_restore_after = None
        if generation != self._card_render_generation or not self.page.winfo_exists():
            return
        self._update_scrollregion()
        self.scroll.yview_moveto(min(1, max(0, y_position)))

    def _bind_filter_wheel(self, combo):
        # The widget binding runs before TCombobox, which changes the value on
        # a wheel event. Its separate popup/listbox keeps its native bindings.
        combo.bind("<MouseWheel>", self._filter_mousewheel)
        combo.bind("<Button-4>", self._filter_mousewheel)
        combo.bind("<Button-5>", self._filter_mousewheel)

    def _filter_mousewheel(self, event):
        combo = event.widget
        if combo.instate(("pressed",)):
            return None
        self.form_view.scroll_wheel(event)
        self._schedule_daily_hover_refresh()
        # Even a fractional wheel event must not run TCombobox::Scroll.
        return "break"

    def _mousewheel(self, event):
        if not self.page.winfo_exists():
            return None
        # Only registered filter widgets intercept their own wheel. The native
        # listbox of a posted combobox is not a Python Combobox instance.
        widget=event.widget
        if widget.winfo_toplevel()!=self.page.winfo_toplevel():
            return None  # a transient's widget path can still start with the page path
        while widget is not self.page:
            if widget is None or isinstance(widget,(tk.Text,tk.Listbox,ttk.Treeview,ttk.Combobox)):
                return None  # the innermost scrollable owns the gesture, including its edges
            widget=getattr(widget,"master",None)
        if ".popdown." in str(event.widget):
            return None
        self.form_view.scroll_wheel(event)
        self._schedule_daily_hover_refresh()
        return "break"

    def _mousewheel_linux(self, event):
        return self._mousewheel(event)

    def _navigate(self, callback):
        try:
            callback()
        except Exception as exc:
            self.status_var.set(f"打开页面失败 · {type(exc).__name__}")

    def _draw_quota_progress(self, key):
        item = self.quota_widgets.get(key)
        if not item:
            return
        canvas = item["progress"]
        if not canvas.winfo_exists():
            return
        width = max(1, canvas.winfo_width())
        canvas.delete("all")
        height = max(1, canvas.winfo_height())
        canvas.create_rectangle(0, 0, width, height, fill=TRACK, outline="")
        remaining = item["remaining"]
        if remaining is not None:
            color = GREEN if remaining >= 30 else ORANGE
            canvas.create_rectangle(0, 0, width * remaining / 100, height, fill=color, outline="")

    def _update_quota(self):
        history_count = len(self.history_rows)
        latest = max((row.get("ts") or 0 for row in self.history_rows), default=0)
        history_note = (
            f"历史采样 {history_count:,} 次 · 最近 {_stamp(latest)}"
            if history_count else "暂无历史采样"
        )
        self.quota_history_label.configure(text=history_note)
        for key, item in self.quota_widgets.items():
            remaining = remaining_percent(self.quota, key)
            item["remaining"] = remaining
            if remaining is None:
                item["value"].configure(text="待核实", fg=MUTED)
            else:
                item["value"].configure(text=f"{remaining:g}%", fg=FG)
            reset_at = self.quota.get(item["reset_key"]) if isinstance(self.quota, dict) else None
            reset_note = f"预计重置  {_stamp(reset_at)}" if reset_at else "重置时间待确认"
            item["note"].configure(text=reset_note)
            self._draw_quota_progress(key)

    def _search_changed(self, *_args):
        if self._suspend_filters:
            return
        if self.search_after is not None:
            try:
                self.page.after_cancel(self.search_after)
            except tk.TclError:
                pass
        self.search_after = self.page.after(180, self._filter_changed)

    def _range_changed(self, *_args):
        if self._suspend_filters:
            return
        self.active_day = None
        self._update_custom_range_controls()
        self._filter_changed()

    def _update_custom_range_controls(self):
        self._draw_range_control()

    def _draw_range_control(self):
        canvas = getattr(self, "range_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        self.range_hitboxes = []
        height = max(30, canvas.winfo_height())
        total_width = sum(item[2] for item in RANGE_PRESETS) + 4
        canvas.configure(scrollregion=(0, 0, total_width, height))
        _rounded_rect(canvas, 1, 2, total_width - 1, height - 2, 9,
                      fill=TRACK, outline="")
        x = 3
        for label, value, width in RANGE_PRESETS:
            selected = self.range_var.get() == value
            if selected:
                _rounded_rect(canvas, x, 4, x + width, height - 4, 7,
                              fill="#34414b", outline="")
            canvas.create_text(x + width / 2, height / 2, text=label,
                               fill=FG if selected else MUTED,
                               font=typefont("label" if selected else "caption"))
            self.range_hitboxes.append((x, x + width, value))
            x += width

    def _range_clicked(self, event):
        x = self.range_canvas.canvasx(event.x)
        for left, right, value in self.range_hitboxes:
            if left <= x <= right:
                self.range_var.set(value)
                return "break"
        return None

    def _apply_custom_range(self):
        if self.range_var.get() != "自定义日期":
            self._suspend_filters = True
            self.range_var.set("自定义日期")
            self._suspend_filters = False
            self._update_custom_range_controls()
        self.active_day = None
        self._filter_changed()

    def _filter_changed(self, *_args):
        if self._suspend_filters:
            return
        self._cancel_after("search_after")
        self.limit = INITIAL_CARD_COUNT
        if self._machine_ranking_open and self._machine_ranking_key is not None:
            if self._machine_ranking_key[-1] != (self.agent_var.get() == "合并子代理"):
                self._machine_ranking_page = 0
                self._render_machine_ranking()
        self.render(reset=True)

    def _clear_filters(self):
        self._suspend_filters = True
        self.range_var.set("近 30 天")
        self.model_var.set("全部模型")
        self.source_var.set("全部来源")
        self.sort_var.set("消耗最多")
        self.agent_var.set("合并子代理")
        self.search_var.set("")
        self.range_from_var.set("")
        self.range_to_var.set("")
        self.range_error_var.set("")
        self.active_day = None
        self._suspend_filters = False
        self._update_custom_range_controls()
        if self.search_after is not None:
            try:
                self.page.after_cancel(self.search_after)
            except tk.TclError:
                pass
            self.search_after = None
        self._filter_changed()

    def _select_rows(self, *, ignore_day=False, ignore_model=False, base_rows=None):
        selected_model = "全部模型" if ignore_model else self.model_var.get()
        try:
            since, until = range_bounds(
                self.range_var.get(),
                start_date=self.range_from_var.get(),
                end_date=self.range_to_var.get(),
                now=getattr(self, "_range_now", None),
            )
        except ValueError as exc:
            self.range_error_var.set(str(exc))
            return []
        self.range_error_var.set("")
        rows = filter_rows(
            self.rows if base_rows is None else base_rows,
            since=since,
            until=until,
            model=selected_model,
            source=self.source_var.get(),
            parents=self.parents,
        )
        if self.active_day and not ignore_day:
            rows = [row for row in rows if local_day(row.get("ts")) == self.active_day]
        return rows

    def _select_data(self, *, ignore_day=False, ignore_model=False):
        cache_key = (
            self._data_revision, id(self.rows), id(self.parents), self.account_key,
            self.range_var.get(), self.range_from_var.get(), self.range_to_var.get(),
            self.model_var.get(), self.source_var.get(), self.active_day,
            self.agent_var.get(), bool(ignore_day), bool(ignore_model),
        )
        if cache_key != self._session_cache_key:
            rows = self._select_rows(ignore_day=ignore_day, ignore_model=ignore_model)
            sessions = group_sessions(
                rows, self.parents,
                merge_children=self.agent_var.get() == "合并子代理",
            )
            for session in sessions:
                turn_ids = " ".join(
                    str(row.get("turn") or row.get("turn_id") or "")
                    for row in session["rows"]
                )
                fields = (
                    session["title"], session["role"], session["model_label"],
                    session.get("thread_id") or "", session.get("parent_thread_id") or "",
                    " ".join(session["thread_ids"]), " ".join(session["models"]), turn_ids,
                )
                session["_search_text"] = " ".join(fields).casefold()
            self._session_cache_key = cache_key
            self._session_cache = sessions
        sessions = list(self._session_cache or ())
        query = self.search_var.get().strip().casefold()
        if query:
            sessions = [session for session in sessions if query in session["_search_text"]]

        if SORTS.get(self.sort_var.get()) == "time":
            sessions.sort(key=lambda item: item["latest_ts"], reverse=True)
        else:
            sessions.sort(key=lambda item: (item["total"], item["latest_ts"]), reverse=True)
        measured_rows = [row for session in sessions for row in session["rows"]]
        return sessions, measured_rows

    def _update_summary(self, sessions, rows):
        usage = totals(rows)
        self.composition_usage = usage
        self.price_report = pricing.summarize_prices(rows)
        priced = self.price_report[0]
        self.price_value.set(priced.label)
        self.summary_values["total"].configure(text=_format_count(usage["total"]))
        self.summary_values["sessions"].configure(text=f"{len(sessions):,}")
        self.summary_values["rounds"].configure(text=f"{usage['rounds']:,}")
        ratio = f"{usage['cache_rate']:.1%}" if usage["cache_rate"] is not None else "—"
        self.summary_values["cache"].configure(text=ratio)
        for key in ("non_cached", "cached", "output"):
            self.composition_values[key].configure(text=_format_count(usage[key]))
        self._draw_composition(usage)

    def _update_selection_label(self):
        parts = []
        if self.range_var.get() == "自定义日期":
            start = self.range_from_var.get().strip() or "?"
            end = self.range_to_var.get().strip() or "?"
            parts.append(f"{start} 至 {end}")
        if self.active_day:
            parts.append(f"日期 {self.active_day}")
        if self.model_var.get() != "全部模型":
            parts.append(self.model_var.get())
        if self.source_var.get() != "全部来源":
            parts.append(self.source_var.get())
        self.selection_var.set(" · ".join(parts))

    def render(self, reset=False):
        if not hasattr(self, "scroll") or not self.scroll.winfo_exists():
            return
        self._range_now = datetime.now().timestamp()
        generation = self._cancel_card_render()
        y_position = 0 if reset else self.scroll.yview()[0]

        sessions, rows = self._select_data()
        chart_signature = (
            self._data_revision, id(self.rows), id(self.parents), self.account_key,
            self.range_var.get(), self.range_from_var.get(), self.range_to_var.get(),
            self.model_var.get(), self.source_var.get(), self.active_day,
        )
        if chart_signature != self._chart_signature:
            daily_rows = self._select_rows(ignore_day=True)
            self._update_daily_coverage(daily_rows)
            model_rows = self._select_rows(ignore_model=True)
            start_day, end_day = self._chart_date_bounds(daily_rows)
            self.daily_series = daily_model_usage(
                daily_rows, start_date=start_day, end_date=end_day
            )
            self.model_data = model_usage(model_rows)
            self._prepare_daily_series()
            self._chart_signature = chart_signature
            self._draw_daily()
            self._draw_models()
            self._schedule_daily_hover_refresh()
        self._update_summary(sessions, rows)
        self._update_selection_label()
        self.sessions = sessions
        self.limit = min(max(INITIAL_CARD_COUNT, self.limit), len(sessions))
        self.list_meta_var.set(
            f"{len(sessions):,} 个会话 · {len(rows):,} 轮 · 0 个已显示"
        )
        for widget in self.cards_frame.winfo_children():
            widget.destroy()
        self.load_more_button = None
        if not sessions:
            tk.Label(self.cards_frame, text="当前筛选条件下没有计量记录。",
                     bg=BG, fg=MUTED, font=(FONT, 10), pady=26).pack(fill="x")
            self.list_meta_var.set(f"0 个会话 · {len(rows):,} 轮 · 0 个已显示")
            self._schedule_scroll_restore(generation, y_position)
        else:
            self._render_card_batch(sessions[:self.limit], row_count=len(rows))
            self._schedule_scroll_restore(generation, y_position)

    def _chart_date_bounds(self, rows):
        if self.range_var.get() == "全部历史":
            days = [local_day(row.get("ts")) for row in rows]
            days = [day for day in days if day]
            return (min(days), max(days)) if days else (None, None)
        try:
            since, until = range_bounds(
                self.range_var.get(),
                start_date=self.range_from_var.get(),
                end_date=self.range_to_var.get(),
                now=getattr(self, "_range_now", None),
            )
        except ValueError:
            return None, None
        start_day = local_day(since) if since else None
        end_stamp = until - 1 if until is not None else getattr(
            self, "_range_now", datetime.now().timestamp()
        )
        end_day = local_day(end_stamp)
        if start_day is None:
            days = [local_day(row.get("ts")) for row in rows]
            days = [day for day in days if day]
            start_day = min(days) if days else None
        return start_day, end_day

    def _update_daily_coverage(self, rows):
        start_day, end_day = self._chart_date_bounds(rows)
        if not start_day or not end_day:
            self.daily_coverage_var.set("统计日期暂无记录")
            if self.range_var.get() != "自定义日期":
                self.range_from_var.set("")
                self.range_to_var.set("")
            return

        def label(day):
            value = datetime.strptime(day, "%Y-%m-%d")
            return f"{value.year}年{value.month}月{value.day}日"

        self.range_from_var.set(start_day)
        self.range_to_var.set(end_day)
        coverage = label(start_day)
        if start_day != end_day:
            coverage += f" — {label(end_day)}"
        self.daily_coverage_var.set(f"统计日期 {coverage}")

    def _prepare_daily_series(self):
        model_totals = Counter()
        for day in self.daily_series:
            model_totals.update(day["models"])
        ranked = [name for name, _value in model_totals.most_common()]
        if len(ranked) > len(MODEL_PALETTE):
            visible = ranked[:len(MODEL_PALETTE) - 1] + ["其他模型"]
        else:
            visible = ranked
        self.daily_color_map = {
            name: MODEL_PALETTE[index % len(MODEL_PALETTE)]
            for index, name in enumerate(visible)
        }
        self.daily_model_totals = {name: 0 for name in visible}
        prepared = []
        for day in self.daily_series:
            model_values = {
                name: day["models"].get(name, 0)
                for name in visible if name != "其他模型"
            }
            if "其他模型" in visible:
                model_values["其他模型"] = sum(
                    value for name, value in day["models"].items()
                    if name not in visible
                )
            model_values = {name: value for name, value in model_values.items() if value}
            for name, value in model_values.items():
                self.daily_model_totals[name] += value
            prepared.append({
                **day,
                "models": model_values,
                "total": sum(model_values.values()),
                "has_records": bool(day["models"]),
            })
        self.daily_series = prepared
        self._render_daily_legend()

    def _render_daily_legend(self, _event=None):
        canvas = self.daily_legend
        canvas.delete("all")
        width = canvas.winfo_width()
        if width <= 1:
            return  # The initial Configure supplies the actual card width.
        font = tkfont.Font(root=canvas, font=typefont("caption"))
        line_height = font.metrics("linespace") + 5
        grand_total = sum(self.daily_model_totals.values())
        x, y = 2, 0
        if not grand_total:
            canvas.create_text(x, line_height / 2, text="当前范围暂无模型用量",
                               fill=MUTED, font=typefont("caption"), anchor="w")
        else:
            names = sorted(self.daily_model_totals, key=self.daily_model_totals.get, reverse=True)
            shares = {name: f"{self.daily_model_totals[name] / grand_total:.1%}" for name in names}
            reserved = max(font.measure(f"●   {share}") for share in shares.values())
            labels = _chart_model_labels(names, font, min(230, width - reserved - 8))
            for name in names:
                text = f"● {labels[name]}  {shares[name]}"
                size = font.measure(text)
                if x > 2 and x + size + 2 > width:
                    x, y = 2, y + line_height
                canvas.create_text(x, y + line_height / 2, text=text, anchor="w",
                                   fill=self.daily_color_map[name], font=typefont("caption"))
                x += size + 16
        if int(canvas.cget("height")) != y + line_height:
            canvas.configure(height=y + line_height)

    def _draw_composition(self, usage):
        canvas = getattr(self, "composition_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        height = max(12, canvas.winfo_height())
        values = (
            (usage["non_cached"], ORANGE),
            (usage["cached"], BLUE),
            (usage["output"], GREEN),
        )
        total = sum(value for value, _color in values)
        canvas.create_rectangle(0, 3, width, height - 3, fill=TRACK, outline="")
        if not total:
            return
        x = 0
        for value, color in values:
            if value <= 0:
                continue
            segment = width * value / total
            canvas.create_rectangle(x, 3, x + segment, height - 3,
                                    fill=color, outline="")
            x += segment

    def _daily_range_key(self):
        preset = self.range_var.get()
        if preset == "自定义日期":
            return preset, self.range_from_var.get().strip(), self.range_to_var.get().strip()
        return (preset,)

    def _daily_visible_anchor(self):
        # Keep a date, not a percentage: the timeline can grow or its slots resize.
        boxes = self.daily_hitboxes
        if not boxes:
            return None
        offset = self.daily_canvas.canvasx(0)
        start, end, _ = boxes[0]
        slot = end - start
        index = min(len(boxes) - 1, max(0, math.floor((offset - start) / slot)))
        left, _, row = boxes[index]
        return row["day"], (offset - left) / slot

    def _draw_daily(self):
        canvas = getattr(self, "daily_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        range_key = self._daily_range_key()
        if range_key != self._daily_range_seen:
            self._daily_range_seen = range_key
            self._daily_follow_latest = True
        anchor = None if self._daily_follow_latest else self._daily_visible_anchor()
        axis = self.daily_axis
        canvas.delete("all")
        axis.delete("all")
        self.daily_hitboxes = []
        self.daily_bar_items = {}
        self.daily_model_items = {}
        self._daily_hover_day = None
        width = max(250, canvas.winfo_width())
        height = max(210, canvas.winfo_height())
        rows = self.daily_series
        if not rows:
            axis.configure(width=1)
            canvas.configure(scrollregion=(0, 0, width, height))
            canvas.xview_moveto(0)
            canvas.create_text(width / 2, height / 2, text="暂无每日用量记录",
                               fill=MUTED, font=typefont("caption"))
            return

        maximum = max((row["total"] for row in rows), default=1) or 1
        raw_step = max(1, maximum / 4)
        magnitude = 10 ** math.floor(math.log10(raw_step))
        scaled_step = raw_step / magnitude
        nice_factor = next(
            factor for factor in (1, 2, 2.5, 5, 10)
            if scaled_step <= factor
        )
        tick_step = max(1, math.ceil(nice_factor * magnitude))
        axis_maximum = tick_step * 4

        font = tkfont.Font(root=canvas, font=typefont("caption"))
        value_font = tkfont.Font(root=canvas, font=typefont("label"))
        ticks = [_compact_count(tick_step * tick) for tick in range(5)]
        amounts = [_format_count(row["total"]) if row.get("has_records", True) else "—"
                   for row in rows]
        dates = [row["day"][5:] for row in rows]
        axis_width = max(52, max(map(font.measure, ticks)) + 14)
        if int(axis.cget("width")) != axis_width:
            axis.configure(width=axis_width)
        left, right_pad = 4, 12
        gap = max(font.metrics("linespace"), value_font.metrics("linespace")) + 2
        available_width = max(1, width - left - right_pad)
        # Canvas text bounds include an extra pixel at either edge. Keep a
        # readable gap after that margin, including with scaled Windows fonts.
        label_gutter = max(14, math.ceil(font.metrics("linespace") * .8))
        slot = max(max(map(font.measure, set(dates))), max(map(value_font.measure, set(amounts)))) + label_gutter + 2
        # Show whole date/value pairs on a fresh period or “latest” view.
        # Merely using the minimum slot clips the first visible number midway.
        visible_slots = max(1, min(len(rows), int(available_width // slot)))
        step = max(slot, available_width / visible_slots)
        virtual_width = max(width, left + right_pad + step * len(rows))
        right = virtual_width - right_pad
        canvas.configure(scrollregion=(0, 0, virtual_width, height))
        top, bottom = 16, height - 2 * gap - 6
        plot_height = max(12, bottom - top)
        bar_width = max(3, min(26, step * 0.68))

        for tick, label in enumerate(ticks):
            fraction = tick / 4
            y = bottom - plot_height * fraction
            canvas.create_line(left, y, right, y, fill=TRACK, dash=(2, 3))
            axis.create_text(axis_width - 5, y, text=label,
                             fill=MUTED, font=typefont("caption"), anchor="e", tags="daily-axis")

        for index, row in enumerate(rows):
            center = left + step * (index + 0.5)
            x0, x1 = center - bar_width / 2, center + bar_width / 2
            y = bottom
            for model, value in row["models"].items():
                segment_height = plot_height * value / axis_maximum
                if segment_height > 0:
                    y -= segment_height
                    color = self.daily_color_map.get(model, BLUE)
                    model_item = self.daily_model_items.get(model)
                    if model_item is None:
                        model_tag = f"daily-model-{len(self.daily_model_items)}"
                        model_item = (model_tag, color, _dim_color(color))
                        self.daily_model_items[model] = model_item
                    model_tag, _original, dimmed = model_item
                    item_id = canvas.create_rectangle(
                        x0, y, x1, y + segment_height,
                        fill=color, outline="",
                        tags=("daily-bar", f"daily-day-{index}", model_tag),
                    )
                    self.daily_bar_items.setdefault(row["day"], []).append(
                        (item_id, color, dimmed)
                    )
            if row["day"] == self.active_day:
                canvas.create_rectangle(x0 - 2, top - 2, x1 + 2, bottom + 1,
                                        outline=GREEN, width=1)
            self.daily_hitboxes.append((left + step * index, left + step * (index + 1), row))
            canvas.create_text(center, bottom + 3, text=dates[index], anchor="n",
                               fill=TIME_INK, font=typefont("axis"), tags="daily-date")
            canvas.create_text(center, bottom + gap + 3, text=amounts[index], anchor="n",
                               fill=FG, font=typefont("label"), tags="daily-amount")
        if self._daily_follow_latest:
            canvas.xview_moveto(1)
        elif anchor:
            day, partial_slot = anchor
            index = bisect_left(rows, day, key=lambda item: item["day"])
            if index == len(rows):
                index -= 1
            offset = left + step * (index + partial_slot)
            canvas.xview_moveto(max(0, offset) / virtual_width)

    def _daily_scrolled(self, first, last):
        self.daily_scrollbar.set(first, last)
        self.daily_latest_button.configure(state="disabled" if float(last) >= 0.999 else "normal")

    def _daily_jump_latest(self):
        self._daily_follow_latest = True
        self.daily_canvas.xview_moveto(1)
        self._schedule_daily_hover_refresh()

    def _daily_shift_wheel(self, event):
        button = getattr(event, "num", None)
        if button in (4, 5):
            notches = 1 if button == 4 else -1
        else:
            raw = self._daily_wheel_remainder + int(getattr(event, "delta", 0) or 0)
            notches = int(raw / 120)
            self._daily_wheel_remainder = raw - notches * 120
        if notches:
            self._daily_xview("scroll", -notches, "units")
        return "break"

    def _daily_configured(self, _event=None):
        self._draw_daily()
        self._schedule_daily_hover_refresh()

    def _daily_xview(self, *args):
        canvas = getattr(self, "daily_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.xview(*args)
        self._daily_follow_latest = canvas.xview()[1] >= 0.999
        self._schedule_daily_hover_refresh()

    def _schedule_daily_hover_refresh(self):
        if self._daily_hover_refresh_after is not None or not self.page.winfo_exists():
            return
        try:
            self._daily_hover_refresh_after = self.page.after_idle(
                self._refresh_daily_hover
            )
        except tk.TclError:
            self._daily_hover_refresh_after = None

    def _refresh_daily_hover(self):
        self._daily_hover_refresh_after = None
        canvas = getattr(self, "daily_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        try:
            pointer_x = canvas.winfo_pointerx() - canvas.winfo_rootx()
            pointer_y = canvas.winfo_pointery() - canvas.winfo_rooty()
        except tk.TclError:
            return
        if 0 <= pointer_x < canvas.winfo_width() and 0 <= pointer_y < canvas.winfo_height():
            self._daily_update_hover(pointer_x, pointer_y)
        else:
            self._daily_leave()

    def _daily_motion(self, event):
        self._daily_update_hover(event.x, event.y)

    def _daily_update_hover(self, pointer_x, pointer_y):
        canvas = self.daily_canvas
        if not canvas.winfo_exists():
            return
        chart_x = canvas.canvasx(pointer_x)
        boxes = self.daily_hitboxes
        index = bisect_left(boxes, chart_x, key=lambda item: item[1])
        selected = boxes[index][2] if index < len(boxes) and boxes[index][0] <= chart_x else None
        if selected is None:
            self._daily_leave()
            return
        day = selected["day"]
        view_key = (day, canvas.canvasx(0), canvas.winfo_width(), canvas.winfo_height())
        if day == self._daily_hover_day and view_key == self._daily_tooltip_view:
            return
        self._daily_tooltip_view = view_key
        if day != self._daily_hover_day:
            self._set_daily_hover(day)
            self._daily_hover_day = day
        self._draw_daily_tooltip(selected, pointer_x, pointer_y)

    def _set_daily_hover(self, day):
        canvas = self.daily_canvas
        try:
            previous = self._daily_hover_day
            if not previous or day is None:
                for tag, original, dimmed in self.daily_model_items.values():
                    canvas.itemconfigure(tag, fill=dimmed if day is not None else original)
            elif previous != day:
                for item_id, _original, dimmed in self.daily_bar_items.get(previous, ()):
                    canvas.itemconfigure(item_id, fill=dimmed)
            if day is not None:
                for item_id, original, _dimmed in self.daily_bar_items.get(day, ()):
                    canvas.itemconfigure(item_id, fill=original)
        except tk.TclError:
            return

    def _daily_leave(self, _event=None):
        canvas = getattr(self, "daily_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        if self._daily_hover_day is not None:
            self._set_daily_hover(None)
        self._daily_hover_day = None
        canvas.delete("daily-tooltip")

    def _draw_daily_tooltip(self, selected, pointer_x, pointer_y):
        canvas = self.daily_canvas
        canvas.delete("daily-tooltip")
        details = sorted(selected["models"].items(), key=lambda item: -item[1])
        font = tkfont.Font(root=canvas, font=typefont("caption"))
        total_label = (f"合计 {_format_chart_count(selected['total'])} Token"
                       if selected.get("has_records", True) else "本机没有可核对的用量记录")
        interrupted_label = ""
        if selected.get("interrupted_turns", 0):
            interrupted_label = (f"其中失败／中断 {selected['interrupted_turns']} 轮："
                                 f"{_format_chart_count(selected['interrupted_tokens'])} Token")
        date_label = str(selected["day"])
        try:
            date_value = datetime.strptime(selected["day"], "%Y-%m-%d")
            date_label = f"{date_value.year}年{date_value.month}月{date_value.day}日"
        except (TypeError, ValueError):
            pass
        formatted_values = [_format_chart_count(value) for _name, value in details]
        value_width = max((font.measure(value) for value in formatted_values), default=0)
        longest_label_width = max(
            (font.measure(name) for name, _value in details), default=0
        )
        desired_width = max(
            400,
            font.measure(total_label) + 36,
            font.measure(interrupted_label) + 36,
            longest_label_width + value_width + 58,
        )
        panel_width = min(466, desired_width, max(1, canvas.winfo_width() - 12))
        row_height = max(17, font.metrics("linespace") + 1)
        # Native Tk wrapping (particularly mixed CJK + grouped numbers) does
        # not have a fixed line count at 125–200% DPI. Measure its real bbox.
        def text_height(text, role):
            item = canvas.create_text(0, 0, text=text, anchor="nw", width=max(1, panel_width - 26),
                                      font=typefont(role))
            box = canvas.bbox(item)
            canvas.delete(item)
            return max(row_height, box[3] - box[1] + 1)
        date_height = text_height(date_label, "label")
        total_height = text_height(total_label, "label")
        extra = text_height(interrupted_label, "caption") if interrupted_label else 0
        details_y = 14 + date_height + total_height + extra
        panel_height = details_y + max(1, len(details)) * row_height + 6

        visible_left = canvas.canvasx(0)
        visible_right = canvas.canvasx(canvas.winfo_width())
        visible_top = canvas.canvasy(0)
        labels = canvas.bbox("daily-date")
        visible_bottom = labels[1] if labels else canvas.canvasy(canvas.winfo_height())
        available_rows = max(1, int((visible_bottom - visible_top - details_y - 18) // row_height))
        overflow = len(details) - available_rows + 1 if len(details) > available_rows else 0
        if overflow:
            details = details[:max(0, available_rows - 1)]
            panel_height = details_y + available_rows * row_height + 6
        chart_y = canvas.canvasy(pointer_y)
        minimum_x = visible_left + 6
        maximum_x = max(minimum_x, visible_right - panel_width - 6)
        hitbox = next((item for item in self.daily_hitboxes if item[2] is selected), None)
        if hitbox is None:
            hitbox = next((item for item in self.daily_hitboxes if item[2]["day"] == selected["day"]), None)
        center = (hitbox[0] + hitbox[1]) / 2 if hitbox else canvas.canvasx(pointer_x)
        step = hitbox[1] - hitbox[0] if hitbox else 12
        bar_left, bar_right = center - step * 0.34, center + step * 0.34
        right_x = min(max(bar_right + 12, minimum_x), maximum_x)
        left_x = min(max(bar_left - panel_width - 12, minimum_x), maximum_x)
        right_clear = right_x >= bar_right + 4
        left_clear = left_x + panel_width <= bar_left - 4
        if right_clear:
            x = right_x
        elif left_clear:
            x = left_x
        else:
            x = right_x if abs(right_x + panel_width / 2 - center) >= abs(left_x + panel_width / 2 - center) else left_x

        minimum_y = visible_top + 6
        maximum_y = max(minimum_y, visible_bottom - panel_height - 6)
        y = min(max(chart_y + 12, minimum_y), maximum_y)

        _rounded_rect(
            canvas, x, y, x + panel_width, y + panel_height, 9,
            fill="#11171c", outline="#35404a", width=1,
            tags=("daily-tooltip",),
        )
        canvas.create_text(
            x + 12, y + 9, text=date_label, fill=FG, width=max(1, panel_width-26),
            font=typefont("label"), anchor="nw", tags=("daily-tooltip",),
        )
        canvas.create_text(
            x + 12, y + 8 + date_height,
            text=total_label, width=max(1, panel_width-26),
            fill=FG, font=typefont("label"), anchor="nw",
            tags=("daily-tooltip",),
        )
        canvas.create_line(
            x + 10, y + details_y - 3, x + panel_width - 10, y + details_y - 3,
            fill=BORDER, tags=("daily-tooltip",),
        )
        if interrupted_label:
            canvas.create_text(x + 12, y + 8 + date_height + total_height, text=interrupted_label,
                               width=max(1, panel_width-26), fill=ORANGE,
                               font=typefont("caption"), anchor="nw", tags=("daily-tooltip",))
        if not details and not overflow:
            canvas.create_text(
                x + 12, y + details_y, text=("当天记录为 0 Token" if selected.get("has_records") else "当天无用量记录"), fill=MUTED,
                font=typefont("caption"), anchor="nw", tags=("daily-tooltip",),
            )
        else:
            # A wide Windows font can crowd a model ID and the same amount
            # written twice (compact + exact). Keep the exact value first.
            values = [
                value if font.measure(name) + font.measure(value) + 58 <= panel_width
                else f"{tokens:,}"
                for (name, tokens), value in zip(details, formatted_values)
            ]
            value_width = max((font.measure(value) for value in values), default=0)
            label_width = max(24, panel_width - value_width - 58)
            for index, (name, value) in enumerate(details):
                row_y = y + details_y + index * row_height
                color = self.daily_color_map.get(name, BLUE)
                canvas.create_oval(
                    x + 12, row_y + 4, x + 20, row_y + 12,
                    fill=color, outline="", tags=("daily-tooltip",),
                )
                label = _middle_ellipsis(name, font, label_width)
                canvas.create_text(
                    x + 27, row_y, text=label, fill=FG,
                    font=typefont("caption"), anchor="nw", tags=("daily-tooltip",),
                )
                canvas.create_text(
                    x + panel_width - 12, row_y,
                    text=values[index], fill=FG,
                    font=typefont("caption"), anchor="ne", tags=("daily-tooltip",),
                )
        if overflow:
            canvas.create_text(x + 12, y + details_y + len(details) * row_height,
                               text=f"另 {overflow} 个模型 · 点柱查看", fill=TIME_INK,
                               font=typefont("caption"), anchor="nw", tags=("daily-tooltip",))
        canvas.tag_raise("daily-tooltip")

    def _draw_models(self):
        canvas = getattr(self, "model_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        self.model_hitboxes = []
        width = canvas.winfo_width()
        rows = self.model_data[:7]
        font = tkfont.Font(root=canvas, font=typefont("caption"))
        # Reserve space from actual font metrics, not from the previous canvas
        # height, so DPI changes and a newly filtered ranking fit consistently.
        top = 4
        row_height = max(24, font.metrics("linespace") + 10)
        height = 2 * top + row_height * max(1, len(rows))
        if int(canvas.cget("height")) != height:
            canvas.configure(height=height)
        if len(self.model_data) > len(rows):
            self.model_footer.configure(text=f"显示前 {len(rows)} 个模型")
            if not self.model_footer.winfo_manager():
                self.model_footer.pack(fill="x", padx=12, pady=(0, 8))
        else:
            self.model_footer.pack_forget()
        if width <= 1:
            return
        if not rows:
            canvas.create_text(width / 2, height / 2, text="暂无模型用量记录",
                               fill=MUTED, font=typefont("caption"))
            return

        counts = [_format_count(row["total"]) for row in rows]
        count_font = tkfont.Font(root=canvas, font=typefont("label"))
        bar_right = width - max(count_font.measure(count) for count in counts) - 16
        labels = _chart_model_labels(
            [row["model"] for row in rows], font, max(0, min(230, bar_right - 48))
        )
        bar_left = max(font.measure(label) for label in labels.values()) + 16
        bar_width = max(0, bar_right - bar_left)
        maximum = max((row["total"] for row in rows), default=1) or 1
        for index, row in enumerate(rows):
            y = top + index * row_height
            model = row["model"]
            canvas.create_text(4, y + row_height / 2, text=labels[model],
                               fill=FG, font=typefont("caption"), anchor="w", tags=("rank-model",))
            if bar_width:
                canvas.create_rectangle(bar_left, y + 4, bar_right, y + row_height - 4,
                                        fill=TRACK, outline="")
                filled = bar_width * row["total"] / maximum
                color = GREEN if model == self.model_var.get() else MODEL_PALETTE[index % len(MODEL_PALETTE)]
                canvas.create_rectangle(bar_left, y + 4, bar_left + filled,
                                        y + row_height - 4, fill=color, outline="")
            canvas.create_text(width - 4, y + row_height / 2,
                               text=counts[index], fill=FG, font=typefont("label"),
                               anchor="e", tags=("rank-count",))
            self.model_hitboxes.append((y, y + row_height, model))

    def _daily_clicked(self, event):
        x = self.daily_canvas.canvasx(event.x)
        for left, right, row in self.daily_hitboxes:
            day = row["day"]
            if left <= x <= right:
                self.active_day = None if self.active_day == day else day
                self.limit = INITIAL_CARD_COUNT
                self.render()
                return "break"
        return None

    def _model_clicked(self, event):
        for top, bottom, model in self.model_hitboxes:
            if top <= event.y <= bottom:
                self.model_var.set("全部模型" if self.model_var.get() == model else model)
                return "break"
        return None

    def _model_exact_clicked(self, event):
        for top, bottom, model in self.model_hitboxes:
            if top <= event.y <= bottom:
                row = next((item for item in self.model_data if item["model"] == model), None)
                if row is not None:
                    messagebox.showinfo("精确 Token 数量", f"{model}  {exact(row['total'])}",
                                        parent=self.page)
                    return "break"
        return None

    def _load_more(self):
        previous_limit = self.limit
        new_limit = min(len(self.sessions), previous_limit + PAGE_SIZE)
        if new_limit <= previous_limit:
            return
        y_position = self.scroll.yview()[0]
        if self.load_more_button is not None:
            self.load_more_button.destroy()
            self.load_more_button = None
        generation = self._cancel_card_render()
        self.limit = new_limit
        self._render_card_batch(
            self.sessions[previous_limit:self.limit],
            base_count=previous_limit,
        )
        self._schedule_scroll_restore(generation, y_position)

    def _price_for_conversation(self, session):
        merge=self.agent_var.get()=="合并子代理"
        cache_key=(self._data_revision,id(self.rows),id(self.parents),merge)
        if self._conversation_price_key!=cache_key:
            self._conversation_prices=conversation_price_index(self.rows,self.parents,merge)
            self._conversation_price_key=cache_key
        return _conversation_price_summary(session,self._conversation_prices)

    def _card(self, session):
        box = tk.Frame(self.cards_frame, bg=CARD, highlightbackground=BORDER,
                       highlightthickness=1, padx=12, pady=9)
        box.pack(fill="x", pady=(0, 8))

        title_row = tk.Frame(box, bg=CARD)
        title_row.pack(fill="x")
        title = session["title"]
        tk.Label(title_row, text=title[:54] + ("…" if len(title) > 54 else ""),
                 bg=CARD, fg=FG, font=(FONT, 10, "bold"), anchor="w").pack(
                     side="left", fill="x", expand=True)
        tk.Label(title_row, text=_stamp(session["latest_ts"]), bg=CARD, fg=GREEN,
                 font=typefont("caption"), anchor="e").pack(side="right")

        identity = session.get("thread_id")
        identity_text = f"编号 {identity[-8:]}" if identity else "旧记录 · 未关联会话 ID"
        if session["child_thread_ids"] and self.agent_var.get() == "合并子代理":
            identity_text += f"  ·  已合并 {len(session['child_thread_ids'])} 个子代理会话"
        elif session.get("parent_thread_id"):
            identity_text += f"  ·  子代理，父会话 {session['parent_thread_id'][-8:]}"
        tk.Label(box, text=identity_text, bg=CARD, fg=MUTED,
                 font=typefont("caption"), anchor="w").pack(fill="x", pady=(3, 0))
        tk.Label(box, text=f"{session['model_label']}  ·  {session['rounds']:,} 轮  ·  {session['role']}",
                 bg=CARD, fg=MUTED, font=typefont("caption"), anchor="w").pack(fill="x", pady=(2, 6))

        metrics = tk.Frame(box, bg=CARD)
        metrics.pack(fill="x")
        input_tokens = _number(session["input"])
        cached = min(input_tokens, _number(session["cached"]))
        cache_rate = f"{cached / input_tokens:.1%}" if input_tokens else "—"
        scope, report, subtotal = self._price_for_conversation(session)
        for column, (label, value) in enumerate((
            ("累计 Token", _format_count(session["total"])),
            ("输入缓存命中", cache_rate),
            ("累计耗时", _format_duration(session["duration_ms"])),
            (scope, report[0].label),
        )):
            metrics.grid_columnconfigure(column, weight=1, uniform="card-metric")
            tile = tk.Frame(metrics, bg=CARD)
            tile.grid(row=0, column=column, sticky="nsew", padx=(0, 5))
            tk.Label(tile, text=label, bg=CARD, fg=LABEL_INK,
                     font=typefont("label"), anchor="w").pack(fill="x")
            metric = tk.Label(tile, text=value, bg=CARD, fg=FG,
                              font=(FONT, 10, "bold"), anchor="w")
            metric.pack(fill="x", pady=(1, 0))
            if column == 0:
                _bind_exact_tokens(metric, self.page, lambda: [("累计 Token", session["total"])])
            elif column == 3 and subtotal is not None:
                tk.Label(tile,text=f"筛选内 {subtotal[0].label}",bg=CARD,fg=MUTED,
                         font=typefont("caption"),anchor="w").pack(fill="x",pady=(1,0))

        self._cache_bar(box, session)
        detail = dashboard_body(box, CARD)
        key = session["key"]
        toggle = tk.Button(
            box, text="▾ 轮次详情" if key in self.open_details else "▸ 轮次详情",
            command=lambda: self._toggle_details(session, detail, toggle),
            bg=CARD, fg=BLUE, activebackground=CARD, activeforeground=FG,
            relief="flat", font=typefont("caption"), anchor="w", cursor="hand2",
        )
        toggle.pack(anchor="w", pady=(4, 0))
        if key in self.open_details:
            self._render_turns(session, detail)
            detail.pack(fill="x", pady=(5, 0))

    def _cache_bar(self, parent, session):
        input_tokens = _number(session["input"])
        cached = min(input_tokens, _number(session["cached"]))
        non_cached = max(0, input_tokens - cached)
        output = _number(session["output"])
        parts = ((non_cached, ORANGE), (cached, BLUE), (output, PURPLE))
        bar = tk.Canvas(parent, height=8, bg=TRACK, highlightthickness=0, bd=0)
        bar.pack(fill="x", pady=(7, 4))

        def draw(event=None):
            width = max(0, event.width if event else bar.winfo_width())
            bar.delete("all")
            denominator = sum(value for value, _color in parts)
            if not denominator or not width:
                return
            left = 0
            for value, color in parts:
                right = left + width * value / denominator
                if value:
                    bar.create_rectangle(left, 0, right, 8, fill=color, outline="")
                left = right

        bar.bind("<Configure>", draw)
        legend = tk.Frame(parent, bg=CARD)
        legend.pack(fill="x")
        for column, (name, value, color) in enumerate((
            ("非缓存输入", non_cached, ORANGE),
            ("缓存输入", cached, BLUE),
            ("输出", output, PURPLE),
        )):
            legend.grid_columnconfigure(column, weight=1, uniform="cache-legend")
            cell = tk.Frame(legend, bg=CARD)
            cell.grid(row=0, column=column, sticky="nsew")
            tk.Label(cell, text="● " + name, bg=CARD, fg=color,
                     font=typefont("caption"), anchor="w").pack(fill="x")
            amount = tk.Label(cell, text=_format_count(value), bg=CARD, fg=FG,
                              font=typefont("label"), anchor="w")
            amount.pack(fill="x")
            _bind_exact_tokens(amount, self.page, lambda label=name, count=value: [(label, count)])

    def _toggle_details(self, session, detail, button):
        key = session["key"]
        if key in self.open_details:
            self.open_details.remove(key)
            detail.pack_forget()
            button.configure(text="▸ 轮次详情")
            return
        self.open_details.add(key)
        button.configure(text="▾ 轮次详情")
        self._render_turns(session, detail)
        detail.pack(fill="x", pady=(5, 0))
        self.content.update_idletasks()
        self._update_scrollregion()

    def _render_turns(self, session, detail):
        from .price_details_ui import metric_grid
        for widget in detail.winfo_children():
            widget.destroy()
        limit = self.detail_limits.get(session["key"], DETAIL_PAGE_SIZE)
        rows = session["rows"]
        self._render_conversation_cost(session,detail)
        for row in rows[:limit]:
            line = tk.Frame(detail, bg=BG, padx=8, pady=6)
            line.pack(fill="x", pady=(0, 3))
            thread_id = str(row.get("thread_id") or "")
            source_label = ""
            if thread_id and thread_id != session.get("thread_id"):
                source_label = f"子代理 {thread_id[-8:]} · "
            turn_id = str(row.get("turn") or row.get("turn_id") or "")
            turn_label = f"轮次 {turn_id[-8:]}  ·  " if turn_id else ""
            outcome = usage_status_label(row)
            tk.Label(
                line,
                text=f"{source_label}{turn_label}{_stamp(row.get('ts'))}  ·  {row.get('model') or '未知模型'}  ·  {outcome}",
                bg=BG, fg=ORANGE if row.get("usage_status") in ("failed", "aborted") else MUTED,
                font=typefont("caption"), anchor="w",
            ).pack(fill="x")
            input_tokens = _number(row.get("input"))
            cached = min(input_tokens, _number(row.get("cached")))
            non_cached = input_tokens - cached
            total = row.get("total")
            if total is None:
                total = input_tokens + _number(row.get("output"))
            metric_grid(line, (
                ("非缓存输入", _format_chart_count(non_cached)), ("缓存读取", _format_chart_count(cached)),
                ("输出", _format_chart_count(row.get("output"))), ("其中：推理", _format_chart_count(row.get("reasoning"))),
                ("总 Token", _format_chart_count(total)), ("耗时", _format_duration(row.get("duration_ms"))),
                ("首 Token", _format_duration(row.get("first_ms"))), ("API 参考费用", pricing.summarize_prices((row,))[0].label),
            ))
        if len(rows) > limit:
            remaining = len(rows) - limit
            tk.Button(
                detail, text=f"加载更早轮次（剩余 {remaining:,}）",
                command=lambda: self._load_more_turns(session, detail),
                bg=CARD, fg=BLUE, activebackground=BORDER,
                activeforeground=FG, relief="flat", font=typefont("caption"),
                pady=5, cursor="hand2",
            ).pack(fill="x", pady=(2, 0))

    def _render_conversation_cost(self, session, detail):
        from .price_details_ui import open_price_details, line
        scope, report, subtotal = self._price_for_conversation(session)
        total = report[0]
        panel = tk.Frame(detail, bg=BG, padx=10, pady=8)
        panel.pack(fill="x", pady=(0, 7))
        line(panel, f"{scope}  {total.label}", bold=True, size=10)
        line(panel, f"已估 {total.known:,}/{total.seen:,} 轮 · 仅计本机已收录数据 · 非实际账单", color=MUTED)
        if subtotal is not None:
            part = subtotal[0]
            line(panel, f"筛选内 {part.label}（已估 {part.known:,}/{part.seen:,} 轮）", color=BLUE)
        ttk.Button(panel, text="查看费用明细 ›", command=lambda: open_price_details(
            panel, report, scope.split(" · ", 1)[0])).pack(anchor="w", pady=(3, 0))


    def _load_more_turns(self, session, detail):
        key = session["key"]
        self.detail_limits[key] = self.detail_limits.get(key, DETAIL_PAGE_SIZE) + DETAIL_PAGE_SIZE
        self._render_turns(session, detail)
        self.content.update_idletasks()
        self._update_scrollregion()

    def _build_load_state(self):
        # Cover the initial placeholders, rather than rendering zeros before I/O
        # finishes. Keep the actual dashboard mounted so position/filters survive.
        self.load_cover = tk.Frame(self.page, bg=BG)
        body = tk.Frame(self.load_cover, bg=BG)
        body.place(relx=.5, rely=.34, anchor="center")
        self.load_title = tk.Label(body, bg=BG, fg=FG, font=(FONT, 15, "bold"))
        self.load_title.pack()
        self.load_detail = tk.Label(body, bg=BG, fg=MUTED, font=(FONT, 10),
                                    justify="center", wraplength=320)
        self.load_detail.pack(pady=(8, 10))
        self.load_meter = tk.Label(body, text="●   ·   ·", bg=BG, fg=BLUE, font=(FONT, 10))
        self._load_ticks = 0
        self.load_retry = ttk.Button(body, text="重新读取", command=self.refresh)
        self.load_badge = tk.Frame(self.page, bg=CARD, padx=9, pady=4,
                                   highlightbackground=BORDER, highlightthickness=1)
        self.load_badge_text = tk.Label(self.load_badge, bg=CARD, fg=BLUE, font=typefont("caption"))
        self.load_badge_text.pack(side="left")
        self.badge_retry = ttk.Button(self.load_badge, text="重试", command=self.refresh)
        self._show_load_state("initial")
        self.page.bind("<Destroy>", self._dispose_snapshot, add="+")

    def _show_load_state(self, state, reason=""):
        self.load_state = state
        self._cancel_after("_busy_hint")
        self.load_meter.pack_forget()
        self.load_retry.pack_forget()
        self.load_badge.place_forget()
        self.badge_retry.pack_forget()
        if state in ("initial", "failed"):
            self.load_cover.place(x=0, y=0, relwidth=1, relheight=1)
            self.load_cover.lift()
            if state == "initial":
                self.load_title.configure(text="正在加载用量统计", fg=FG)
                self.load_detail.configure(text="正在读取本机账本并核对会话归属…")
                self.load_meter.pack()
                self.load_meter.configure(text="●   ·   ·")
                self._load_ticks = 0
            else:
                self.load_title.configure(text="用量统计读取失败", fg=ORANGE)
                self.load_detail.configure(text=f"没有得到本次统计结果（{reason}）。")
                self.load_retry.pack()
        else:
            self.load_cover.place_forget()
            if state in ("partial", "refreshing", "stale"):
                self.load_badge_text.configure(
                    text={"partial":"已显示本机账本 · 正在核对账号","refreshing":"正在更新 · 显示上次结果",
                          "stale":"更新失败 · 保留上次结果"}[state],
                    fg=ORANGE if state=="stale" else BLUE)
                if state=="stale":
                    self.badge_retry.pack(side="left", padx=(8,0))
                self.load_badge.place(relx=1, x=-20, y=5, anchor="ne")
                self.load_badge.lift()

    def _dispose_snapshot(self, event):
        if event.widget is not self.page:
            return
        self._snapshot_stop.set()
        self.account_loader.close()
        for attribute in ("_snapshot_poll", "_busy_hint", "search_after",
                          "_daily_hover_refresh_after", "_scroll_restore_after"):
            self._cancel_after(attribute)
        # Tcl trace commands outlive their widgets unless explicitly removed.
        # Break their reference to the page on the Tk thread before any worker
        # can collect a disposed Tk variable or call a leftover callback.
        for variable, command in self._variable_traces:
            try:
                variable.trace_remove("write", command)
            except tk.TclError:
                pass
        self._variable_traces.clear()
        for sequence, command in self._wheel_bindings:
            try:
                self._wheel_scope.unbind(sequence, command)
            except tk.TclError:
                pass
        self._wheel_bindings.clear()

    def refresh(self):
        """Start or coalesce a refresh. Only the UI thread may touch Tk."""
        if self._snapshot_stop.is_set():
            return
        if self._snapshot_running:
            self._snapshot_pending = True
            return
        self._snapshot_running = True
        self.current_csv_button.configure(state="disabled")
        if not self._snapshot_ready:
            self._show_load_state("initial")
        else:
            # Most refreshes are fast: don't flash a banner every time the clock ticks.
            self._busy_hint = self.page.after(250, lambda: self._show_load_state("refreshing"))
        Thread(target=load_into_queue,
               args=(self.store, self.account_loader, self._snapshot_stop, self._snapshot_queue),
               daemon=True,name="CCC-usage-page").start()
        self._snapshot_poll = self.page.after(45, self._finish_snapshot)

    def _finish_snapshot(self):
        self._snapshot_poll = None
        if self._snapshot_stop.is_set():
            return
        try:
            stage, data, error = self._snapshot_queue.get_nowait()
        except Empty:
            if self.load_state=="initial":
                self._load_ticks += 1
                if self._load_ticks % 5 == 0:
                    phases = ("●   ·   ·","·   ●   ·","·   ·   ●")
                    self.load_meter.configure(text=phases[(self._load_ticks//5)%3])
            self._snapshot_poll = self.page.after(60, self._finish_snapshot)
            return
        if stage=="partial" and (self._snapshot_ready or self.account_key!="*"):
            # Never replace a previous complete snapshot (or a selected user)
            # with partial, unfiltered data.
            self._snapshot_poll = self.page.after(45, self._finish_snapshot)
            return
        if not error:
            try:
                self._apply_snapshot(data)
            except Exception as exc:
                error = type(exc).__name__
                # A renderer may have invalidated its own cache before failing.
                # Don't show an incomplete redraw as though it were last-good.
                self.usage_signature = self.quota_signature = None
                if self._last_good_snapshot is not None:
                    try:
                        self._apply_snapshot(self._last_good_snapshot)
                    except Exception:
                        self._snapshot_ready = False
                        self.usage_signature = self.quota_signature = None
        if error:
            self.current_csv_button.configure(state="disabled")
            self._show_load_state("stale" if self._snapshot_ready else "failed", error)
            self.status_var.set(f"用量读取失败（{error}）")
        else:
            self._snapshot_ready = True
            self._last_good_snapshot = data
            self._show_load_state("partial" if stage=="partial" else "ready")
        if stage=="partial":
            self._snapshot_poll = self.page.after(60, self._finish_snapshot)
            return
        self._snapshot_running = False
        if self._snapshot_pending:
            self._snapshot_pending = False
            self.refresh()

    def _apply_snapshot(self, data):
        parents = self.parents if data.warnings[0] else data.parents
        history = self.history_rows if data.warnings[1] else data.history
        quota = self.quota if data.warnings[2] else data.quota
        parent_status, history_status, quota_status = data.warnings
        if not quota_status:
            self.current_account = data.account
        owners, _, partial, account_version = data.attribution
        self._account_loading_seen = False
        self.local_account_keys = set(owners.values()) if owners else set()
        self._account_ready = not partial
        self.account_box.configure(state="disabled" if partial else "readonly")
        self.machine_ranking_button.configure(state="disabled" if partial else "normal")
        self.current_csv_button.configure(state=(
            "normal" if _account_export_ready(not partial, partial, owners, self.account_key) else "disabled"
        ))
        signature = (data.row_signature,tuple(sorted(parents.items())),account_version,
                     self.current_account, local_day(datetime.now().timestamp()))
        self.parents = parents
        if signature != self.usage_signature:
            self.all_rows = data.combined
            self.usage_signature = signature
            self._session_cache = None
            self._update_account_choices()
            self._rebuild_account_filters()
            self._session_cache_key = None
            self._chart_signature = None
            self.render()

        history_signature = tuple(
            (row.get("ts"), row.get("five"), row.get("week"),
             row.get("five_reset"), row.get("week_reset"))
            for row in history
        )
        quota_signature = (repr(quota), history_signature)
        if quota_signature != self.quota_signature:
            self.quota = quota
            self.history_rows = history
            self.quota_signature = quota_signature
            self._update_quota()

        if partial:
            account_status = " · 账号归属加载中，仅显示账本已有记录"
        elif owners is None:
            account_status = " · 账号归属暂不可用，未归属记录已隔离显示"
        else:
            account_status = ""
        self.refresh_note = parent_status + history_status + quota_status + account_status
        self.status_var.set(
            f"{self.account_var.get()}视图 · {len(self.rows):,}/{len(self.all_rows):,} 条本机轮次 · "
            f"{format_dt(datetime.now(),'%H:%M:%S')} 更新{self.refresh_note}"
        )


def build(parent, store, *, open_quota=None, open_export=None):
    """Pack the usage page and return a no-argument refresh callback."""
    page = _CardsPage(parent, store, open_quota=open_quota, open_export=open_export)
    return page.refresh
