"""Searchable, local-cache-backed selectors for continuation rules."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

_UUID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)


def session_candidates(store):
    """Merge current-account indexed names with already-loaded context metadata."""
    rows = {}
    for tid, title in dict(getattr(store, "titles", {}) or {}).items():
        if isinstance(tid, str) and _UUID.fullmatch(tid) and isinstance(title, str):
            rows[tid.lower()] = {"id": tid.lower(), "title": title.strip() or "未命名会话"}
    try:
        context = store.context_rows()
    except (AttributeError, RuntimeError):
        context = ()
    for row in context or ():
        if not isinstance(row, dict):
            continue
        tid = row.get("thread_id")
        if not isinstance(tid, str) or not _UUID.fullmatch(tid):
            continue
        item = rows.setdefault(tid.lower(), {"id": tid.lower(), "title": "未命名会话"})
        item["title"] = str(row.get("title") or item["title"])
        if row.get("model"):
            item["model"] = str(row["model"])
        if type(row.get("ts")) in (int, float):
            item["ts"] = int(row["ts"])
    return sorted(rows.values(), key=lambda item: (-(item.get("ts") or 0), item["title"].casefold(), item["id"]))


def model_candidates(store):
    catalog = getattr(store, "catalog", None)
    if catalog is None:
        catalog = store.get("catalog")
    return sorted(key for key in (catalog or {}) if isinstance(key, str) and key)


def parse_session_paste(value):
    """Accept existing thread ID formats plus complete official ChatGPT links."""
    from .thread_ids import parse

    lines = [line.strip() for line in str(value).splitlines() if line.strip()]
    normalized = []
    for line in lines:
        if _UUID.fullmatch(line):
            normalized.append(line)
            continue
        parts = urlsplit(line)
        if (parts.scheme.lower() not in ("http", "https")
                or (parts.hostname or "").lower() not in {"chatgpt.com", "chat.openai.com"}
                or parts.username or parts.password):
            # Keep the canonical parser's exact accepted deep-link forms/errors.
            normalized.append(line)
            continue
        ids = [segment for segment in parts.path.split("/") if _UUID.fullmatch(segment)]
        if len(ids) != 1:
            normalized.append(line)
        else:
            normalized.append(ids[0])
    return parse("\n".join(normalized))


def filter_candidates(items, query, kind):
    needle = query.strip().casefold()
    if not needle:
        return list(items)
    result = []
    for item in items:
        if kind == "session":
            text = " ".join(str(item.get(key, "")) for key in ("title", "id", "model", "ts"))
        else:
            text = str(item)
        if needle in text.casefold():
            result.append(item)
    return result
