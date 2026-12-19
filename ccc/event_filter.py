def scheduler_event(message):
    if not isinstance(message, dict):
        return None
    method = message.get("method")
    if method == "account/rateLimits/updated":
        return {"method": method, "params": {}}
    if method != "turn/completed":
        return None
    params = message.get("params")
    if not isinstance(params, dict):
        return None
    thread_id, turn = params.get("threadId"), params.get("turn")
    if not isinstance(thread_id, str) or not thread_id.strip() or len(thread_id)>256 or not isinstance(turn, dict):
        return None
    turn_id, status = turn.get("id"), turn.get("status")
    if (not isinstance(turn_id, str) or not turn_id.strip() or len(turn_id)>256
            or not isinstance(status, str) or not status.strip() or len(status)>64):
        return None
    clean_turn = {"id": turn_id, "status": status}
    error = turn.get("error")
    if isinstance(error, dict):
        from .sessions import _error_code
        try:
            code = _error_code(error)
        except RecursionError:
            code = None
        if isinstance(code, str) and 0 < len(code) <= 96 and all(c.isascii() and (c.isalnum() or c == "_") for c in code):
            clean_turn["error"] = {"codexErrorInfo": code}
    return {"method": method, "params": {"threadId": thread_id, "turn": clean_turn}}
