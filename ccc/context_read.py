"""Read approximate context usage from the bounded tail of a Codex JSONL file."""

import json
import os
import re


_LIMIT = 512 * 1024
_RELEVANT = re.compile(rb'"type"\s*:\s*"(?:compacted|context_compacted|token_count)"')


def read(path):
    result = dict(used=None, window=None, compactions=0, truncated=False)
    try:
        with open(path, "rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            start = max(0, size - _LIMIT)
            stream.seek(max(0,start-1))
            partial = start and stream.read(1) != b"\n"
            tail = stream.read(_LIMIT)
    except (OSError, TypeError, ValueError):
        return result

    result["truncated"] = start > 0
    if partial:
        # Treat the first byte as a boundary marker. If it is not a newline,
        # discard the rest of that potentially incomplete record.
        _, _, tail = tail.partition(b"\n")

    event_compactions = 0
    top_compactions = 0
    for line in tail.split(b"\n"):
        if not _RELEVANT.search(line):
            continue
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict):
            continue
        kind = record.get("type")
        if kind == "compacted":
            top_compactions += 1
            result["used"] = result["window"] = None
            continue
        if kind != "event_msg":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "context_compacted":
            event_compactions += 1
            result["used"] = result["window"] = None
        elif kind == "token_count":
            info = payload.get("info")
            if not isinstance(info, dict):
                continue
            usage = info.get("last_token_usage")
            if not isinstance(usage, dict):
                continue
            used = usage.get("total_tokens")
            window = info.get("model_context_window")
            if type(used) is int and used >= 0 and type(window) is int and window > 0:
                result["used"] = used
                result["window"] = window

    result["compactions"] = max(event_compactions, top_compactions)
    return result
