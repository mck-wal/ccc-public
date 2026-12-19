"""Shared compact formatting for Token counts shown in the UI."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext


def _decimal(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return number if number.is_finite() else None


def _trim(number):
    rendered = format(number, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def _exact(number):
    rendered = format(number, ",f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


_UNITS = (
    (Decimal(10_000), "万"),
    (Decimal(100_000_000), "亿"),
    (Decimal(1_000_000_000_000), "万亿"),
)


def exact(value):
    """Keep the unscaled value available for inspection and copying."""
    number = _decimal(value)
    return "—" if number is None else _exact(number)


def compact(value):
    """Group small counts, scale larger counts by 万/亿/万亿."""
    number = _decimal(value)
    if number is None:
        return "—"
    if not number:
        return "0"
    absolute = number.copy_abs()
    if absolute < _UNITS[0][0]:
        return _exact(number)

    index = max(i for i, (unit, _) in enumerate(_UNITS) if absolute >= unit)
    # Keep rounding deterministic even for integers larger than binary-float precision.
    with localcontext() as context:
        context.prec = max(28, number.adjusted() + 4)
        while True:
            unit, suffix = _UNITS[index]
            scaled = (number / unit).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if scaled.copy_abs() < 10_000 or index == len(_UNITS) - 1:
                return f"{_trim(scaled)}{suffix}"
            index += 1


def compact_with_exact(value):
    """For roomy details, put the compact label first and the exact value alongside."""
    readable = compact(value)
    precise = exact(value)
    return readable if readable == precise else f"{readable}（{precise}）"


def compact_chart(value):
    """Use the shared Chinese notation for chart tick labels."""
    return compact(value)
