import re


def parse(text: str) -> dict:
    rules = {}
    for line_no, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        prefix = f"第 {line_no} 行："
        if len(fields) != 3:
            raise ValueError(prefix + "需要模型名、五小时保留百分比和周保留百分比")
        model, five, week = fields
        if model != "*" and not re.fullmatch(r"gpt-[A-Za-z0-9][A-Za-z0-9._-]*", model):
            raise ValueError(prefix + "模型名必须为 * 或 gpt- 开头的原生模型")
        if model in rules:
            raise ValueError(prefix + "模型规则重复")
        if any(not re.fullmatch(r"[0-9]+", value) for value in (five, week)):
            raise ValueError(prefix + "保留百分比必须是 0 到 100 的整数")
        values = [int(five), int(week)]
        if any(value > 100 for value in values):
            raise ValueError(prefix + "保留百分比必须是 0 到 100 的整数")
        rules[model] = values
    return rules


def reason(model: str, rules: dict, q: dict) -> str:
    limits = rules.get(model, rules.get("*", [0, 0]))
    for limit, key, label in zip(limits, ("five_used", "week_used"), ("五小时", "周")):
        if limit <= 0:
            continue
        used = q.get(key)
        if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
            return f"等待{label}额度样本"
        remaining = 100 - used
        if remaining <= limit:
            return f"等待{label}额度恢复（剩余 {remaining:g}%，保留 {limit}%）"
    return ""
