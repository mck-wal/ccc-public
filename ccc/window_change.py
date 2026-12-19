def describe(old, new, now):
    """Return a concise change log for comparable quota snapshots."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return ""
    account = old.get("account")
    pool = old.get("pool")
    states = {"active", "idle", "blocked"}
    if not account or account != new.get("account") or not pool or pool != new.get("pool"):
        return ""
    if old.get("state") not in states or new.get("state") not in states:
        return ""
    try:
        now = float(now)
    except (TypeError, ValueError):
        return ""

    def num(data, key):
        try:
            value = data.get(key)
            return None if value is None else float(value)
        except (TypeError, ValueError):
            return None

    def timing(reset):
        if reset is None:
            return ""
        return "（提前恢复）" if now < reset - 120 else "（正常到期）"

    old_state, new_state = old["state"], new["state"]
    notes, seen = [], set()
    def add(key, message):
        if key not in seen:
            seen.add(key)
            notes.append(message)

    retry = num(old, "retry_at")
    if old_state == "blocked" and new_state in {"active", "idle"}:
        add("availability", "限制解除" + timing(retry))

    for key, label in (("five_used", "五小时"), ("week_used", "每周")):
        before, after = num(old, key), num(new, key)
        if before is not None and after is not None and after < before:
            reset = num(old, "five_reset" if key == "five_used" else "week_reset")
            add(key, "%s用量回落%s" % (label, timing(reset)))

    for key, label in (("five_reset", "五小时"), ("week_reset", "每周")):
        before, after = num(old, key), num(new, key)
        if before is None or after is None or abs(after - before) <= 120:
            continue
        if key == "five_reset" and (old_state, new_state) in {("idle", "idle"), ("idle", "active")}:
            continue
        usage_key = "five_used" if key == "five_reset" else "week_used"
        if usage_key not in seen:
            add(key, "%s重置时刻变更" % label)

    return "；".join(notes)
