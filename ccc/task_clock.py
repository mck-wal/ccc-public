"""Read-only task start estimates. Never schedule or infer quota from dates."""
from datetime import datetime
from time import time

from .clock_ui import format_ts


def _epoch(value):
    # Defensive around missing / legacy data and Windows timestamps.
    return value if type(value) in (float, int) and 0 < value < 4102444800 else 0


def _when(ts, now, tz):
    local = datetime.fromtimestamp(ts, tz)
    day = datetime.fromtimestamp(now, tz).date()
    pattern = "%H:%M" if local.date() == day else ("%m-%d %H:%M" if local.year == day.year else "%Y-%m-%d %H:%M")
    return format_ts(ts, pattern, tz=tz)


def start_label(row, cfg, *, now=None, tz=None):
    now = time() if now is None else now
    clock = lambda ts: _when(ts, now, tz)
    state = row["state"]
    if state in ("running", "done"):
        start = _epoch(row.get("accepted_at"))
        return "已于" + clock(start) + " 开始" if start else ""
    if state != "wait":
        return ""
    if cfg.get("paused"):
        return "调度已暂停"
    if not row.get("account") or row.get("account") != cfg.get("account"):
        return "等待核对任务账户"
    flag = "recovery" if row["kind"] == "resume" and not row.get("followup_due") else "queue"
    if not cfg.get(flag):
        return "自动续作已关闭" if flag == "recovery" else "自动预约已关闭"
    if row.get("network") and not cfg.get("network"):
        return "网络重试已关闭"
    due = _epoch(row.get("due"))
    retry = row.get("network") or row.get("attempts") or row.get("writer_retries")
    if retry and due > now:
        return "预计" + clock(due) + " 重试"
    # Only verified quota waits and reset-trigger appointments may move forward.
    quota_due = _epoch(row.get("quota_due"))
    reset = _epoch(row.get("reset_anchor"))
    eligible_early = bool((quota_due and due == quota_due) or
                          (reset and due == (reset + 59) // 60 * 60))
    floor = _epoch(row.get("quota_earliest")) if eligible_early else due
    if row.get("followup_due"):
        floor = max(floor, _epoch(row["followup_due"]))
    floor = floor if floor > now else 0
    q = cfg.get("quota")
    q = q if isinstance(q, dict) else {}
    age = now - (_epoch(cfg.get("last_probe")) or 0)
    valid = (q.get("pool") == cfg.get("pool") == "codex" and
             q.get("account") == row["account"] and 0 <= age <= 180)
    # Only retry_at represents ALL current quota gates. Never guess from one
    # five-hour/weekly anchor when provider restrictions have no known end.
    if not valid or q.get("state") not in ("blocked", "active", "idle"):
        return ("最早" + clock(floor) + " · 待核实额度") if floor else "等待额度恢复或核实"
    if q["state"] == "blocked":
        eta = _epoch(q.get("retry_at"))
        if eta <= now:
            return ("最早" + clock(floor) + " · 等待额度恢复") if floor else "等待额度恢复"
        if eligible_early and reset:
            eta = max(eta, reset)  # A specific reset event is also a gate.
        if floor:
            if floor >= eta:
                return "预计" + clock(floor) + " 开始 · 不早于预约时间"
            return "预计" + clock(eta) + " 开始 · 最早" + clock(floor)
        return "预计" + clock(eta) + " 开始 · 额度提前恢复则提前开始"
    if eligible_early and due > now:
        return "预计" + clock(max(due, floor)) + " 开始 · 重置提前确认则提前开始"
    if floor:
        return "预计" + clock(floor) + " 开始"
    return "额度可用 · 等待调度"


def clock_config(store):
    return {k: store.get(k) for k in ("quota", "pool", "account", "last_probe",
                                       "paused", "queue", "recovery", "network")}
