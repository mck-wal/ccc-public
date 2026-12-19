"""Recognize a failed execution environment without retaining command text."""
import json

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


def unfinished(path, turn):
    """A separate app-server can report interrupted for another live process."""
    from .turn_usage import _read
    if not isinstance(turn,str) or not turn:
        return False
    data, _ = _read(path)
    activity = False
    for line in reversed(data.splitlines()):
        if not line.strip():
            return False
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return False
        if not isinstance(event, dict) or event.get("type") != "event_msg":
            continue
        p = event.get("payload")
        if not isinstance(p, dict):
            continue
        kind = p.get("type")
        if kind in ("turn_aborted", "task_complete"):
            return False
        if kind == "task_started":
            return p.get("turn_id") == turn
        if kind not in ("item_completed","token_count","user_message","agent_message","context_compacted",
                        "exec_command_begin","exec_command_end","agent_reasoning"):
            return False
        if kind == "item_completed" and p.get("turn_id"):
            if p["turn_id"] != turn:
                return False
            activity = True
    return activity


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
