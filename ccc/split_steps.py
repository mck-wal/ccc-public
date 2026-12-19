"""Parse explicitly separated task steps without generating content."""

import re


_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})(.*)$")


def split(text: str) -> list[tuple[str, str]]:
    """Return (title, body) pairs from 2–30 explicitly separated sections."""
    sections: list[list[str]] = [[]]
    fence: tuple[str, int] | None = None

    for line in text.splitlines():
        match = _FENCE.match(line)
        if fence is not None:
            sections[-1].append(line)
            if match:
                marker, suffix = match.groups()
                if marker[0] == fence[0] and len(marker) >= fence[1] and not suffix.strip():
                    fence = None
            continue

        if line.strip() == "---":
            sections.append([])
            continue

        if match:
            marker, suffix = match.groups()
            if marker[0] != "`" or "`" not in suffix:
                fence = (marker[0], len(marker))
        sections[-1].append(line)

    result: list[tuple[str, str]] = []
    for number, lines in enumerate(sections, 1):
        start, end = 0, len(lines)
        while start < end and not lines[start].strip():
            start += 1
        while end > start and not lines[end - 1].strip():
            end -= 1
        if start == end:
            raise ValueError(f"第 {number} 段缺少标题")
        title = lines[start].strip()
        body_start = start + 1
        while body_start < end and not lines[body_start].strip():
            body_start += 1
        if body_start == end:
            raise ValueError(f"第 {number} 段缺少正文")
        result.append((title, "\n".join(lines[body_start:end])))

    if not 2 <= len(result) <= 30:
        raise ValueError(f"任务必须包含 2 到 30 段，当前有 {len(result)} 段")
    return result
