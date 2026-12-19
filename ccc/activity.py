import json
from datetime import datetime

_EVENTS = {
    "task_started": "检测到轮次开始记录",
    "task_complete": "检测到轮次结束记录",
    "context_compacted": "检测到上下文压缩记录",
    "turn_aborted": "检测到轮次中止记录",
    "agent_message": "检测到代理消息记录",
    "token_count": "检测到 Token 统计记录",
    "exec_command_end": "检测到命令执行结束记录",
    "user_message": "检测到用户消息记录",
}
_LIMIT = 512 * 1024


def recent(path):
    try:
        with open(path, "rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            stream.seek(max(0, size - _LIMIT))
            data = stream.read(_LIMIT)
        if size > _LIMIT:
            if b"\n" not in data:
                return None
            data = data.split(b"\n", 1)[1]
        for line in reversed(data.splitlines()):
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    continue
                kind = record.get("type")
                payload = record.get("payload") or {}
                event = payload.get("type") if isinstance(payload, dict) else None
                if kind == "event_msg" and event in _EVENTS:
                    state = _EVENTS[event]
                    turn = str(payload.get("turn_id") or record.get("turn_id") or "") if event == "task_complete" else ""
                    if event == "task_complete" and payload.get("error"):
                        state = "检测到轮次异常记录"
                elif kind == "response_item" and event in ("function_call", "function_call_output"):
                    state = "检测到工具调用记录" if event == "function_call" else "检测到工具返回记录"
                    turn = ""
                else:
                    continue
                stamp = record.get("timestamp")
                if not isinstance(stamp, str):
                    continue
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    continue
                ts=int(parsed.timestamp())
                if not 946684800<=ts<4102444800:
                    continue
                return {"state": state, "ts": ts, "turn": turn}
            except (ValueError, TypeError, OverflowError, RecursionError):
                continue
    except (OSError, TypeError, ValueError):
        return None
    return None
