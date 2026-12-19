import re

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_UUID_LINE = re.compile(_UUID, re.IGNORECASE)
_URI_LINE = re.compile(rf"codex://threads/({_UUID})", re.IGNORECASE)
_MARKDOWN_LINE = re.compile(rf"\[(?![^\]]*(?:://|{_UUID}))[^\[\]\r\n]+\]\(codex://threads/({_UUID})\)", re.IGNORECASE)


def parse(text):
    if not isinstance(text, str): raise ValueError("输入必须是字符串")
    identifiers, seen = [], set()
    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line: continue
        match = _UUID_LINE.fullmatch(line)
        if match:
            identifier = match.group().lower()
        else:
            match = _URI_LINE.fullmatch(line) or _MARKDOWN_LINE.fullmatch(line)
            if not match: raise ValueError(f"第 {line_number} 行格式无效")
            identifier = match.group(1).lower()
        if identifier not in seen:
            if len(identifiers) >= 500: raise ValueError(f"第 {line_number} 行使有效 ID 数量超过 500 个")
            seen.add(identifier)
            identifiers.append(identifier)
    return identifiers
