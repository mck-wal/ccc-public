"""Export a privacy-filtered Codex usage timeline to CSV."""

from __future__ import annotations

import csv
from . import token_pricing as pricing
from .usage_charts import usage_status_label
import os
from datetime import datetime
from typing import Any


_HEADERS = (
    "类型",
    "时间（本地）",
    "模型",
    "来源/角色",
    "输入 Token",
    "缓存 Token",
    "输出 Token",
    "推理 Token",
    "总计 Token",
    "耗时（毫秒）",
    "首 Token 耗时（毫秒）",
    "5 小时额度剩余（%）",
    "周额度剩余（%）",
    "5 小时额度重置时间（本地）",
    "周额度重置时间（本地）",
    "轮次状态",
    "标准 API 估值低档（USD）", "标准 API 估值高档（USD）", "估值说明", "价目核实日",
)
_FORMULA_START = frozenset("=+-@")


def _local_time(timestamp: Any) -> str:
    """Format a Unix timestamp using the machine's local timezone."""
    if timestamp is None:
        return ""
    return datetime.fromtimestamp(float(timestamp)).astimezone().strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def _remaining_percent(used: Any) -> Any:
    """Convert a used percentage (0-100) to a remaining percentage."""
    if used is None:
        return ""
    return 100 - float(used)


def _safe_cell(value: Any) -> Any:
    """Prefix risky text cells so spreadsheet software will not execute formulas."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value

    text = str(value)
    index = 0
    while index < len(text):
        char = text[index]
        if char.isspace() or ord(char) < 32 or char == "\ufeff":
            index += 1
            continue
        break

    starts_with_control = bool(text) and text[0] in ("\t", "\r", "\n")
    starts_with_formula = index < len(text) and text[index] in _FORMULA_START
    if starts_with_control or starts_with_formula:
        return "'" + text
    return text


def export(path: str | os.PathLike[str], rows: list[dict], history: list[dict]) -> int:
    """Export all selected rows in chronological order, excluding private fields."""
    entries: list[tuple[float, int, list[Any]]] = []
    sequence = 0

    for item in rows:
        timestamp = float(item["ts"])
        record = [
            "轮次",
            _local_time(timestamp),
            item.get("model"),
            item.get("role"),
            item.get("input"),
            item.get("cached"),
            item.get("output"),
            item.get("reasoning"),
            item.get("total"),
            item.get("duration_ms"),
            item.get("first_ms"),
            "",
            "",
            "",
            "",
        ]
        record.append(usage_status_label(item))
        parts, reason = pricing.price_row(item)
        if parts is None:
            record.extend(("", "", reason, pricing.AS_OF))
        else:
            result = pricing.Bucket()
            result.add(item["total"], parts, item["input"])
            note = "跨档待定·非实付" if result.uncertain_turns else "标准估值·非实付"
            reference = pricing.WEB_REFERENCE.get(item["model"])
            if reference:
                note += f"·Web 借用 {reference} 单价"
            record.extend((pricing.usd_csv(result.nano), pricing.usd_csv(result.upper), note, pricing.AS_OF))
        entries.append((timestamp, sequence, record))
        sequence += 1

    for item in history:
        timestamp = float(item["ts"])
        record = [
            "额度",
            _local_time(timestamp),
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            _remaining_percent(item.get("five")),
            _remaining_percent(item.get("week")),
            _local_time(item.get("five_reset")),
            _local_time(item.get("week_reset")),
            "",
            "", "", "", "",
        ]
        entries.append((timestamp, sequence, record))
        sequence += 1

    entries.sort(key=lambda entry: (entry[0], entry[1]))

    target = os.fspath(path)
    descriptor = None
    created_identity = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_BINARY", 0)
        descriptor = os.open(target, flags, 0o666)
        created = os.fstat(descriptor)
        created_identity = (created.st_dev, created.st_ino)

        stream = os.fdopen(descriptor, "w", encoding="utf-8-sig", newline="")
        descriptor = None
        with stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(_HEADERS)
            for _, _, record in entries:
                writer.writerow([_safe_cell(value) for value in record])

        return len(entries)
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        if created_identity is not None:
            try:
                current = os.stat(target, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if (current.st_dev, current.st_ino) == created_identity:
                    try:
                        os.unlink(target)
                    except FileNotFoundError:
                        pass
        raise
