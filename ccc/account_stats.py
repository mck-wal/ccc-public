"""Pure account attribution and usage grouping helpers.

Input rows match Store.usage_rows(): usage columns plus attribution.thread_id.
"""
from hashlib import sha256
from math import isfinite
from numbers import Real
import re

if __package__:
    from .usage_charts import is_complete_turn
else:
    from usage_charts import is_complete_turn


_UUID = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE
)


def _thread_identity(thread_id):
    if not isinstance(thread_id, str) or not thread_id or "\0" in thread_id:
        return None
    # UUIDs use hexadecimal notation. Keep non-UUID strings byte-for-byte.
    return thread_id.lower() if _UUID.fullmatch(thread_id) else thread_id


def anonymous_turn_key(thread_id, turn_id):
    """Return the same opaque identity for matching store and rollout rows."""
    thread_id = _thread_identity(thread_id)
    if not thread_id or not isinstance(turn_id, str) or not turn_id or "\0" in turn_id:
        return None
    try:
        raw = (thread_id + "\0" + turn_id).encode("utf-8")
    except UnicodeEncodeError:
        return None
    return "anon-" + sha256(raw).hexdigest()[:24]


def _turn(row):
    value = row.get("turn") or row.get("turn_id")
    return str(value).strip() if value is not None else ""


def _number(value):
    if type(value) is int:
        return value
    if isinstance(value, Real) and not isinstance(value, bool):
        try:
            return float(value) if isfinite(value) else 0
        except (OverflowError, TypeError, ValueError):
            return 0
    return 0


def combine_usage(rows, owners, extra_rows=()):
    """Copy rows, assign account keys, and prefer stored rows per turn.

    ``owners`` maps thread IDs to known hash16 account keys. Unknown ownership
    stays empty. ``extra_rows`` are already attributed and are lower priority
    than the store rows when both contain the same turn. Anonymous rows use an
    opaque ID, so a matching complete stored row suppresses its anonymous
    duplicate without exposing the original ID or using time/model heuristics.
    """
    owner_by_thread = {}
    for thread_id, key in (owners or {}).items():
        identity = _thread_identity(thread_id)
        if not identity or not isinstance(key, str) or not key:
            continue
        previous = owner_by_thread.setdefault(identity, key)
        if previous != key:
            owner_by_thread[identity] = ""
    result = []
    seen = set()
    anonymous_duplicates = set()
    for source, is_extra in ((rows, False), (extra_rows, True)):
        for row in source or ():
            item = dict(row)
            turn = _turn(item)
            if turn and (turn in seen or (is_extra and turn in anonymous_duplicates)):
                continue
            if turn:
                seen.add(turn)
            if is_extra:
                key = item.get("account_key") or ""
            else:
                thread_id = item.get("thread_id")
                key = item.get("turn_account_key", owner_by_thread.get(_thread_identity(thread_id), ""))
                if is_complete_turn(item):
                    anon_key = anonymous_turn_key(thread_id, item.get("turn") or item.get("turn_id"))
                    if anon_key is not None:
                        anonymous_duplicates.add(anon_key)
            item["account_key"] = key if isinstance(key, str) else ""
            result.append(item)
    return result


def account_label(key, current):
    """Return a human-friendly label without exposing a complete account key."""
    if not key:
        return "未归属"
    suffix = str(key)[-4:]
    return f"当前账号 · …{suffix}" if key == current else f"账号 · …{suffix}"


def stats_ranking(rows, current):
    """Aggregate token totals by account and sort from largest to smallest."""
    groups = {}
    for row in rows or ():
        key = row.get("account_key") or ""
        group = groups.setdefault(key, {
            "account_key": key,
            "account_label": account_label(key, current),
            "turns": 0,
            "input": 0,
            "cached": 0,
            "output": 0,
            "reasoning": 0,
            "total": 0,
        })
        group["turns"] += 1
        for field in ("input", "cached", "output", "reasoning", "total"):
            group[field] += _number(row.get(field))
    return sorted(groups.values(), key=lambda group: (-group["total"], group["account_key"]))


def select_usage(rows, key):
    """Select all rows (``*``), unassigned rows (empty key), or one account."""
    if key == "*":
        return list(rows or ())
    return [row for row in rows or () if (row.get("account_key") or "") == key]
