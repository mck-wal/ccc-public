"""Pure helpers for the local Token usage dashboard."""

from collections import defaultdict
from datetime import datetime, timedelta
from math import isfinite


def number(value):
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _parents_map(parents):
    if not hasattr(parents, "items"):
        return {}
    return {
        str(child).strip(): str(parent).strip()
        for child, parent in parents.items()
        if child and parent and str(child).strip() != str(parent).strip()
    }


_USAGE_STATUS_LABELS = {
    "completed": "已完成", "failed": "失败", "aborted": "已中断", "unknown": "状态未知",
}


def usage_status_label(row):
    """Status describes the outcome, never whether the measured usage counts."""
    return _USAGE_STATUS_LABELS.get(str(row.get("usage_status") or ""), "状态未知")


def is_complete_turn(row):
    """Test completeness of the measurement, not success of the turn."""
    if not isinstance(row, dict):
        return False
    turn_id = str(row.get("turn") or row.get("turn_id") or "").strip()
    if not turn_id:
        return False
    timestamp = row.get("ts")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return False
    if not isfinite(timestamp) or not 946684800 <= timestamp < 4102444800:
        return False
    for key in ("input", "cached", "output", "reasoning", "total"):
        value = row.get(key)
        if type(value) is not int or not 0 <= value < 2**63:
            return False
    return True


def source_of(row, parents=None):
    """Classify a measured turn using its local thread attribution."""
    row = row or {}
    thread_id = str(row.get("thread_id") or "").strip()
    if thread_id.startswith("anon-") or row.get("role") == "本机未归属":
        return "来源未知"
    if row.get("role") == "原生子代理" or thread_id in _parents_map(parents):
        return "子代理"
    if not thread_id:
        return "旧记录"
    return "主会话"


def filter_rows(rows, *, since=0, until=None, model="全部模型",
                source="全部来源", parents=None):
    """Filter and de-duplicate measured turns before session aggregation."""
    parent_map = _parents_map(parents)
    seen = set()
    result = []
    for index, source_row in enumerate(rows or ()):
        row = dict(source_row)
        if not is_complete_turn(row):
            continue
        turn_id = str(row.get("turn") or row.get("turn_id") or "").strip()
        identity = ("turn", turn_id) if turn_id else ("row", index)
        if identity in seen:
            continue
        seen.add(identity)

        ts = number(row.get("ts"))
        if since and ts < since:
            continue
        if until is not None and ts >= until:
            continue

        row_model = str(row.get("model") or "未知模型")
        if model not in (None, "", "全部模型") and row_model != model:
            continue
        row_source = source_of(row, parent_map)
        if source not in (None, "", "全部来源") and row_source != source:
            continue
        row["_source_label"] = row_source
        result.append(row)
    return result


def local_day(ts):
    try:
        value = float(ts)
        if value <= 0:
            return None
        return datetime.fromtimestamp(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _parts(row):
    input_tokens = number(row.get("input"))
    cached = min(input_tokens, number(row.get("cached")))
    output = number(row.get("output"))
    total_value = row.get("total")
    total = input_tokens + output if total_value is None else number(total_value)
    return input_tokens, cached, input_tokens - cached, output, total


def totals(rows):
    result = {
        "input": 0,
        "cached": 0,
        "non_cached": 0,
        "output": 0,
        "reasoning": 0,
        "total": 0,
        "rounds": 0,
        "cache_rate": None,
    }
    for row in rows or ():
        input_tokens, cached, non_cached, output, total = _parts(row)
        result["input"] += input_tokens
        result["cached"] += cached
        result["non_cached"] += non_cached
        result["output"] += output
        result["reasoning"] += number(row.get("reasoning"))
        result["total"] += total
        result["rounds"] += 1
    if result["input"]:
        result["cache_rate"] = result["cached"] / result["input"]
    return result


def daily_usage(rows):
    grouped = defaultdict(list)
    for row in rows or ():
        day = local_day(row.get("ts"))
        if day:
            grouped[day].append(row)

    result = []
    for day in sorted(grouped):
        summary = totals(grouped[day])
        result.append({"day": day, **summary})
    return result


def daily_model_usage(rows, *, start_date=None, end_date=None):
    """Return a complete daily series with Token totals split by model."""
    grouped = defaultdict(lambda: defaultdict(int))
    interrupted = defaultdict(lambda: [0, 0])
    for row in rows or ():
        day = local_day(row.get("ts"))
        if day:
            model = str(row.get("model") or "未知模型")
            total = _parts(row)[4]
            grouped[day][model] += total
            if row.get("usage_status") in ("failed", "aborted"):
                interrupted[day][0] += 1
                interrupted[day][1] += total

    available_days = sorted(grouped)
    if start_date is None:
        start_date = available_days[0] if available_days else None
    if end_date is None:
        end_date = available_days[-1] if available_days else None
    if not start_date or not end_date:
        return []

    try:
        start = datetime.strptime(str(start_date), "%Y-%m-%d").date()
        end = datetime.strptime(str(end_date), "%Y-%m-%d").date()
    except ValueError:
        return []
    if start > end:
        return []

    result = []
    current = start
    while current <= end:
        day = current.strftime("%Y-%m-%d")
        models = dict(grouped.get(day, {}))
        item = {"day": day, "models": models, "total": sum(models.values())}
        if day in interrupted:
            item["interrupted_turns"], item["interrupted_tokens"] = interrupted[day]
        result.append(item)
        current += timedelta(days=1)
    return result


def model_usage(rows):
    grouped = defaultdict(list)
    for row in rows or ():
        grouped[str(row.get("model") or "未知模型")].append(row)
    result = []
    for model, model_rows in grouped.items():
        result.append({"model": model, **totals(model_rows)})
    return sorted(result, key=lambda item: (-item["total"], item["model"].casefold()))


def remaining_percent(quota, key):
    """Return a verified remaining percentage, or None when it is unknown."""
    if not isinstance(quota, dict) or quota.get("state") not in ("active", "blocked", "idle"):
        return None
    used = quota.get(key)
    if isinstance(used, bool) or not isinstance(used, (int, float)):
        return None
    if not 0 <= used <= 100:
        return None
    return max(0.0, min(100.0, 100.0 - used))


def range_start(label, now=None):
    """Return local midnight for the first day of a preset date range."""
    from time import time

    now = time() if now is None else now
    days = {
        "今日": 1,
        "近 7 天": 7,
        "近 30 天": 30,
        "近 90 天": 90,
        "近 1 年": 365,
    }.get(label, 0)
    if not days:
        return 0
    today = datetime.fromtimestamp(now).date()
    start_day = today - timedelta(days=days - 1)
    return datetime.combine(start_day, datetime.min.time()).timestamp()


def date_range_bounds(start_date, end_date):
    """Return local-midnight bounds for an inclusive ISO date range."""
    start_text = str(start_date or "").strip()
    end_text = str(end_date or "").strip()
    try:
        start = datetime.strptime(start_text, "%Y-%m-%d").date()
        end = datetime.strptime(end_text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError("日期格式应为 YYYY-MM-DD") from exc
    if start.strftime("%Y-%m-%d") != start_text or end.strftime("%Y-%m-%d") != end_text:
        raise ValueError("日期格式应为 YYYY-MM-DD")
    if start > end:
        raise ValueError("开始日期不能晚于结束日期")

    since = datetime.combine(start, datetime.min.time()).timestamp()
    until = datetime.combine(end + timedelta(days=1), datetime.min.time()).timestamp()
    return since, until


def range_bounds(label, *, start_date=None, end_date=None, now=None):
    """Return local bounds for inclusive preset dates or a custom date range.

    The one-year preset is 365 local calendar days, including today.
    """
    if label == "自定义日期":
        return date_range_bounds(start_date, end_date)
    days = {
        "今日": 1,
        "近 7 天": 7,
        "近 30 天": 30,
        "近 90 天": 90,
        "近 1 年": 365,
    }.get(label)
    if days is None:
        return 0, None

    from time import time

    now = time() if now is None else now
    today = datetime.fromtimestamp(now).date()
    start_day = today - timedelta(days=days - 1)
    end_day = today + timedelta(days=1)
    since = datetime.combine(start_day, datetime.min.time()).timestamp()
    until = datetime.combine(end_day, datetime.min.time()).timestamp()
    return since, until
