"""Task table sizing and conservative explanations for legacy resume notes."""

from .store import STATES

EXTERNAL_HANDOFF_LABEL = "原会话已接手"
_EXTERNAL_HANDOFF_PREFIX = "原会话已由外部接手"

_TASK_COLUMNS = (
    ("kind", "类型", 78, 68, False),
    ("rank", "优先级", 68, 60, False),
    ("folder", "分组", 88, 70, False),
    ("title", "名称", 220, 170, True),
    ("model", "模型", 160, 138, True),
    ("state", "状态", 100, 92, False),
    ("note", "说明", 285, 190, True),
)

def task_columns(scale=1):
    """Return stable column widths; flexible columns use spare room."""
    return tuple((key, title, int(width * scale), int(minimum * scale), stretch)
                 for key, title, width, minimum, stretch in _TASK_COLUMNS)

def task_state_label(state, note=None):
    """Keep external handoff distinct without changing the scheduler state."""
    if state == "stop" and isinstance(note, str) and note.startswith(_EXTERNAL_HANDOFF_PREFIX):
        return EXTERNAL_HANDOFF_LABEL
    return STATES[state]

def resume_explanation(note):
    """Explain only occupancy proven by the stored note."""
    text = str(note or "")
    if "原会话正由另一写者占用" in text or "原会话仍由另一写者占用" in text:
        return ("明确的写入占用：CCC 未发送续接正文。\n"
                "如已手动继续，无需重新排队；先确认原会话当前轮次。")
    if text.startswith("原会话校验失败，正文未发送。"):
        return ("提交前校验未通过，未发送。旧版未记录具体原因。\n"
                "常见原因可能包括会话状态、模型、目录或权限信息校验不匹配；本记录无法确认具体原因。"
                "如已手动继续，无需重新排队。")
    return ""
