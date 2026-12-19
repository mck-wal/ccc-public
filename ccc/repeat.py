"""Local-calendar recurrence calculations."""

from datetime import datetime, timedelta
from math import isfinite


def next_time(first, pattern, after):
    """Return the next local recurrence strictly after both timestamps."""
    if pattern not in ("daily", "weekdays", "weekly"):
        raise ValueError("invalid repeat pattern")
    try:
        for value in (first, after):
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not isfinite(value)):
                raise ValueError("invalid timestamp")
        anchor = datetime.fromtimestamp(first)
        cutoff = datetime.fromtimestamp(max(first, after))
        day = max(anchor.date() + timedelta(days=1), cutoff.date())
        if pattern == "weekly":
            day += timedelta(days=(anchor.weekday() - day.weekday()) % 7)
        elif pattern == "weekdays" and day.weekday() >= 5:
            day += timedelta(days=7 - day.weekday())

        # Compare actual Unix seconds to account for local clock changes.
        for _ in range(2):
            candidate = datetime.combine(day, anchor.time()).timestamp()
            if candidate > max(first, after):
                return int(candidate) if candidate.is_integer() else candidate
            day += timedelta(days=7 if pattern == "weekly" else 1)
            if pattern == "weekdays" and day.weekday() >= 5:
                day += timedelta(days=7 - day.weekday())
    except (OverflowError, OSError, TypeError) as exc:
        raise ValueError("invalid or out-of-range timestamp") from exc
    raise ValueError("next recurrence is out of range")
