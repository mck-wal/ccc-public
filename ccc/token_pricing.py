"""Offline text-token API valuation. No account lookup, billing or network I/O.

Rates use integer nanodollars per token (= USD per million × 1000); never
round individual requests or substitute a guessed model for an unknown ID.
"""
from dataclasses import dataclass

SOURCE = "https://developers.openai.com/api/docs/pricing"
AS_OF = "2026-12-19"
SHORT_LIMIT = 272_000
# Standard short-context USD list rates; input, cached input, output.
RATES = {
    "gpt-6.3-astra": (8000, 400, 40000),
    "gpt-6.2-astra": (8000, 400, 40000),
    "gpt-6.2-sol": (2000, 100, 10000),
    "gpt-6.1-sol": (2000, 100, 10000),
    "gpt-6.1-terra": (1000, 50, 5000),
    "gpt-6-astra": (10000, 1000, 50000),
    "gpt-6-sol": (2000, 200, 10000),
    "gpt-6-luna": (100, 10, 500),
    "gpt-5.6-sol": (5000, 500, 30000),
}


# Web records have token counts but no billable API SKU. Use explicitly
# supported comparable models for the reference estimate, not actual charges.
WEB_REFERENCE = {
    "chatgpt-web/gpt-6.2-sol": "gpt-6.2-sol",
    "chatgpt-web/gpt-6-sol": "gpt-6-sol",
    "chatgpt-web/gpt-6.2-sol-instant": "gpt-6.2-sol",
    "chatgpt-web/gpt-5.6-sol-instant": "gpt-5.6-sol",
}


def reference_model(model):
    return WEB_REFERENCE.get(model, model) if isinstance(model, str) else None


def price_row(row):
    """Return nanodollar components or a reason; only known IDs or explicit references."""
    model = row.get("model")
    rates = RATES.get(reference_model(model))
    if rates is None:
        return None, "无对应公开 API 价"
    values = [row.get(k) for k in ("input", "cached", "output", "reasoning", "total")]
    if any(type(n) is not int or not 0 <= n < 2**63 for n in values):
        return None, "缺少有效分项"
    inp, cached, output, reasoning, total = values
    if cached > inp or reasoning > output or total != inp + output:
        return None, "Token 分项不一致"
    return ((inp - cached) * rates[0], cached * rates[1], output * rates[2]), None


@dataclass
class Bucket:
    seen: int = 0
    known: int = 0
    tokens: int = 0
    known_tokens: int = 0
    non_cached: int = 0
    cached: int = 0
    output: int = 0
    tier_extra: int = 0
    uncertain_turns: int = 0
    uncertain_tokens: int = 0
    tier_low: int = 0
    reference_turns: int = 0

    @property
    def nano(self):
        return self.non_cached + self.cached + self.output

    @property
    def upper(self):
        return self.nano + self.tier_extra

    def add(self, tokens, parts, input_tokens, *, borrowed_rate=False):
        self.seen += 1
        self.tokens += tokens
        if parts is not None:
            self.known += 1
            self.reference_turns += int(borrowed_rate)
            self.known_tokens += tokens
            self.non_cached += parts[0]
            self.cached += parts[1]
            self.output += parts[2]
            # A completed turn may include many model calls. Its cumulative
            # usage can rule out a long request, never prove one.
            if input_tokens > SHORT_LIMIT:
                self.uncertain_turns += 1
                self.uncertain_tokens += tokens
                self.tier_low += sum(parts)
                self.tier_extra += parts[0] + parts[1] + parts[2] // 2

    @property
    def label(self):
        if not self.seen:
            return "无记录"
        if not self.known:
            return "未估价"
        return self.amount + ("（部分）" if self.known < self.seen else "")

    @property
    def exact_tier(self):
        if not self.seen:
            return "无记录"
        if self.known == self.uncertain_turns:
            return "暂无可定档金额"
        return usd(self.nano - self.tier_low)

    @property
    def amount(self):
        low, high = usd(self.nano), usd(self.upper)
        if low == high:
            return low
        return low + " 至 " + high


def summarize_prices(rows):
    total = Bucket()
    models = {}
    reasons = {}
    for row in rows:
        model = row.get("model") or "未知模型"
        model = model if isinstance(model, str) else "未知模型"
        parts, reason = price_row(row)
        n = row.get("total")
        tokens = n if type(n) is int and 0 <= n < 2**63 else 0
        borrowed_rate = model in WEB_REFERENCE
        total.add(tokens, parts, row.get("input"), borrowed_rate=borrowed_rate)
        models.setdefault(model, Bucket()).add(tokens, parts, row.get("input"), borrowed_rate=borrowed_rate)
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
    return total, models, reasons


def usd(nano):
    if 0 < nano < 10_000_000:
        return "< US$0.01"
    cents = (nano + 5_000_000) // 10_000_000
    return f"US${cents // 100:,}.{cents % 100:02}"


def usd_csv(nano):
    """Exact decimal dollars as a locale-independent CSV value."""
    return f"{nano // 1_000_000_000}.{nano % 1_000_000_000:09d}"
