from datetime import datetime

_METRICS = ("input", "cached", "output", "reasoning", "total")


def summarize(rows, by):
    if by not in {"model", "thread", "day", "role"}:
        raise ValueError("by must be model, thread, day, or role")

    groups = {}
    for row in rows:
        if by == "thread":
            thread_id = row.get("thread_id")
            key = ("thread", thread_id) if thread_id else ("legacy",)
            if thread_id:
                title = row.get("title") or "（无标题）"
                label = f"{title}（{thread_id[-8:]}）"
            else:
                label = "旧记录（无会话 ID）"
        elif by == "day":
            label = datetime.fromtimestamp(row["ts"]).date().isoformat()
            key = label
        else:
            key = row[by]
            label = str(key)

        if key not in groups:
            groups[key] = {
                "label": label,
                "count": 0,
                **{metric: 0 for metric in _METRICS},
            }

        group = groups[key]
        group["count"] += 1
        for metric in _METRICS:
            group[metric] += row[metric]

    result = list(groups.values())
    result.sort(
        key=lambda group: group["label"] if by == "day" else group["total"],
        reverse=True,
    )
    return result