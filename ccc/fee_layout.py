"""Lossless presentation helpers: never abbreviate or round an estimated fee in the UI."""
FEE_BASIS = "费用按公开 API 单价估算，不是实际账单，也不代表订阅扣费。区间表示上下限；标为「部分」时，未估价的轮次不在金额内。"


def wrap_lines(text, width, measure):
    """Prefer spaces between amounts; split an individual token only as a last resort."""
    text = str(text)
    width = max(1, int(width))
    result = []
    while text and measure(text) > width:
        lo, hi = 1, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if measure(text[:mid]) <= width:
                lo = mid
            else:
                hi = mid - 1
        cut = text.rfind(" ", 0, lo + 1)
        if cut <= 0:
            cut = lo
        result.append(text[:cut])
        text = text[cut:].lstrip(" ")
    return tuple(result + ([text] if text else [])) or ("",)
