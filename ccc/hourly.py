from collections import defaultdict
from datetime import datetime
from math import floor


def _hour(ts):
    return datetime.fromtimestamp(ts).replace(minute=0, second=0, microsecond=0)


def _mean_ms(rows, key):
    values = [row[key] for row in rows if row[key] is not None]
    return floor(sum(values) / len(values) + 0.5) if values else None


def _remaining(samples, key):
    values = [sample[key] for _, sample in samples if sample.get(key) is not None]
    if not values:
        return "—"
    first = f"{100 - values[0]:g}%"
    if len(values) == 1:
        return first
    return f"{first} → {100 - values[-1]:g}%"


def hours(rows, history):
    turns_by_hour = defaultdict(list)
    samples_by_hour = defaultdict(list)

    for row in rows:
        turns_by_hour[_hour(row["ts"])].append(row)
    for sample in history:
        samples_by_hour[_hour(sample["ts"])].append((sample["ts"], sample))

    result = []
    all_hours = turns_by_hour.keys() | samples_by_hour.keys()
    for hour in sorted(all_hours, reverse=True):
        turns = turns_by_hour[hour]
        samples = sorted(samples_by_hour[hour], key=lambda item: item[0])
        result.append({
            "label": hour.strftime("%Y-%m-%d %H:00"),
            "count": len(turns),
            "total": sum(row["total"] for row in turns),
            "duration_ms": _mean_ms(turns, "duration_ms"),
            "first_ms": _mean_ms(turns, "first_ms"),
            "samples": len(samples),
            "five": _remaining(samples, "five"),
            "week": _remaining(samples, "week"),
        })
    return result
