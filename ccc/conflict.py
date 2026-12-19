"""Conservative checks for conflicts with existing Codex sessions."""

import json
import ntpath
import os
from datetime import datetime

_TAIL_BYTES = 128 * 1024
_MAX_AGE_SECONDS = 30 * 60


def active(path, now):
    """Return True for an active turn, False for an ended turn, or None if unknown.

    now may be a Unix timestamp in seconds or a datetime.
    """
    try:
        current = now.timestamp() if isinstance(now, datetime) else float(now)
        with open(path, "rb") as stream:
            stat = os.fstat(stream.fileno())
            if current - stat.st_mtime > _MAX_AGE_SECONDS:
                return None
            start = max(0, stat.st_size - _TAIL_BYTES)
            stream.seek(start)
            tail = stream.read(_TAIL_BYTES)

        if start:
            # The first line may have been cut by the byte limit.
            _, separator, tail = tail.partition(b"\n")
            if not separator:
                return None

        for line in reversed(tail.splitlines()):
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("type") != "event_msg":
                continue
            payload = event.get("payload")
            if not isinstance(payload, dict):
                continue
            kind = payload.get("type")
            if kind == "task_started":
                return True
            if kind in ("task_complete", "turn_aborted"):
                return False
    except (OSError, ValueError, TypeError, OverflowError):
        return None
    return None


def same_dir(a,b):
    """Compare normalized absolute Windows directory paths, excluding roots."""
    from .paths import key
    left=key(a)
    return left is not None and ntpath.splitdrive(left)[1] not in ("","\\") and left==key(b)
