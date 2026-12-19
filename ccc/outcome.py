"""Recognize a failed execution environment without retaining command text."""
import json
from datetime import datetime

_UNAVAILABLE = "Failed to create unified exec process: app runtime provisioning service is unavailable"


def command_state(item):
    if not isinstance(item, dict) or item.get("type") not in ("commandExecution", "CommandExecution"):
        return None
    status = item.get("status")
    code = item.get("exitCode", item.get("exit_code"))
    if status == "completed" and type(code) is int and code == 0:
        return False
    output = item.get("aggregatedOutput", item.get("aggregated_output"))
    if (status == "failed" and code == -1 and isinstance(output, str)
            and output.startswith(_UNAVAILABLE)):
        return True
    return None


def blocked(items):
    if not isinstance(items, list):
        return False
    for item in reversed(items):
        state = command_state(item)
        if state is not None:
            return state
    return False


def _event_time(event, payload):
    raw = event.get("timestamp")
    if isinstance(raw, str):
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                return stamp.timestamp()
        except (ValueError, OSError, OverflowError):
            pass
    millis = payload.get("completed_at_ms")
    if type(millis) is int and 0 < millis < 4102444800000:
        return millis / 1000
    started = payload.get("started_at")
    if type(started) is int and 0 < started < 4102444800:
        return started
    return None


def turn_activity(path, turn, thread=None):
    """Return (open, last exact event time). Unknown is distinct from a confirmed end.

    Windows may keep the file's last-write timestamp unchanged while the owner
    holds it open. Never borrow freshness from a different turn or unscoped data.
    """
    from .turn_usage import _read
    if not isinstance(turn,str) or not turn:
        return None, None
    data, _ = _read(path)
    activity = False
    at = None
    for line in reversed(data.splitlines()):
        if not line.strip():
            return None, None
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return None, None
        if not isinstance(event, dict) or event.get("type") != "event_msg":
            continue
        p = event.get("payload")
        if not isinstance(p, dict):
            continue
        kind = p.get("type")
        if thread and p.get("thread_id") not in (None, thread):
            return None, None
        if p.get("turn_id") not in (None, turn):
            return None, None
        if kind in ("turn_aborted", "task_complete"):
            return (False if p.get("turn_id") == turn else None), None
        if kind == "task_started":
            if p.get("turn_id") != turn:
                return None, None
            return True, at if at is not None else _event_time(event, p)
        if kind not in ("item_completed","token_count","user_message","agent_message","context_compacted",
                        "exec_command_begin","exec_command_end","agent_reasoning"):
            return None, None
        if p.get("turn_id") == turn:
            if at is None:
                at = _event_time(event, p)
            if kind == "item_completed":
                activity = True
    return (True, at) if activity else (None, None)


def unfinished(path, turn):
    """A separate app-server can report interrupted for another live process."""
    return turn_activity(path, turn)[0] is True


def recorded_failure(path, thread, turn):
    """Recover evidence after reconnect. Ignore all messages and other turns."""
    from .turn_usage import _read
    data, _ = _read(path)
    for line in reversed(data.splitlines()):
        if b'"item_completed"' not in line or b'"CommandExecution"' not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "event_msg":
            continue
        p = event.get("payload")
        if (not isinstance(p, dict) or p.get("type") != "item_completed"
                or p.get("thread_id") != thread or p.get("turn_id") != turn):
            continue
        state = command_state(p.get("item"))
        if state is not None:
            return state
    return False
