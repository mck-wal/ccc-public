"""Discover and verify native Codex sidebar sections with the local app-server."""
from collections import Counter


class SectionUnavailable(ValueError):
    """The intended native sidebar section could not be verified."""


def valid_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 128
            and all(char.isprintable() and not char.isspace() for char in value))


def fetch(rpc):
    """Read each cursor page from the current official Codex connection."""
    out = {}
    cursor = None
    visited = set()
    for _ in range(20):
        reply = rpc.call("threadSection/list", {"limit": 100, **({"cursor": cursor} if cursor else {})},
                         timeout=6)
        if not isinstance(reply, dict) or not isinstance(reply.get("data"), list):
            raise SectionUnavailable("Codex 分区列表格式不兼容")
        for item in reply["data"]:
            if not isinstance(item, dict):
                raise SectionUnavailable("Codex 分区记录格式不兼容")
            section_id, name = item.get("id"), item.get("name")
            if (not valid_id(section_id) or section_id in out or not isinstance(name, str)
                    or not name.strip() or len(name) > 256 or not name.isprintable()):
                raise SectionUnavailable("Codex 分区记录无效")
            out[section_id] = name.strip()
        cursor = reply.get("nextCursor")
        if cursor is None:
            return out
        if not isinstance(cursor, str) or not cursor or cursor in visited:
            raise SectionUnavailable("Codex 分区列表不完整")
        visited.add(cursor)
    raise SectionUnavailable("Codex 分区列表读取超出上限")


DEFAULT_LABEL = "Codex 默认 · 不指定分区"


def choices(rows, saved=""):
    """Map presentation labels to IDs, including a preserved missing selection."""
    names = Counter(rows.values())
    options = {DEFAULT_LABEL: ""}
    for section_id, name in rows.items():
        label = f"{name} · {section_id[-8:]}" if names[name] > 1 or name == DEFAULT_LABEL else name
        if label in options:
            label = f"{name} · {section_id}"
        while label in options:
            label += " ·"
        options[label] = section_id
    if saved and saved not in options.values():
        label = f"已保存分区 · {saved[-8:]}"
        while label in options:
            label += " ·"
        options[label] = saved
    return options


def _current_section(rpc, thread_id):
    reply = rpc.call("thread/read", {"threadId": thread_id, "includeTurns": False}, timeout=6)
    thread = reply.get("thread") if isinstance(reply, dict) else None
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        raise SectionUnavailable("无法核对预约会话的分区")
    value = thread.get("section")
    if value is None:
        return None
    if not isinstance(value, dict) or not valid_id(value.get("id")):
        raise SectionUnavailable("Codex 分区回读格式不兼容")
    return value["id"]


def confirm_membership(rpc, thread_id, wanted):
    if _current_section(rpc, thread_id) != wanted:
        raise SectionUnavailable("原生分区归属未确认，或已被手动更改")


def assign(rpc, thread_id, wanted):
    """Only an already verified empty appointment may be assigned."""
    current = _current_section(rpc, thread_id)
    if current == wanted:
        return
    if current is not None:
        raise SectionUnavailable("预约会话已在另一个分区，不覆盖手动选择")
    reply = rpc.call("thread/section/move", {"threadId": thread_id, "sectionId": wanted},
                     timeout=10)
    if not isinstance(reply, dict):
        raise SectionUnavailable("Codex 分区指派无回执")
    confirm_membership(rpc, thread_id, wanted)
