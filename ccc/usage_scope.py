"""Usage-only evidence. Never used to authorize a cross-workspace send."""
import json
try:
    from .quota import _RESET_DRIFT_TOLERANCE_SECONDS as DRIFT
except ImportError:  # standalone accounting reader
    from quota import _RESET_DRIFT_TOLERANCE_SECONDS as DRIFT

MAX_SIGNATURES = 12

def fingerprint(limits):
    if not isinstance(limits, dict) or limits.get("limit_id") != "codex":
        return None
    marks = {}
    for field in ("primary", "secondary"):
        period = limits.get(field)
        if not isinstance(period, dict):
            return None
        mins = period.get("window_minutes", period.get("window_duration_mins"))
        at = period.get("resets_at")
        if type(mins) is not int or mins not in (300, 10080) or type(at) is not int or not 946684800 <= at < 4102444800:
            return None
        marks[mins] = at
    return (marks[300], marks[10080]) if len(marks) == 2 else None

def encode(marks):
    if not isinstance(marks,(list,tuple)) or len(marks)>MAX_SIGNATURES:
        return "[]"
    pairs=set()
    for pair in marks:
        if (not isinstance(pair,(list,tuple)) or len(pair)!=2 or
                any(type(n) is not int or not 946684800<=n<4102444800 for n in pair)):
            return "[]"
        pairs.add(tuple(pair))
    return json.dumps(sorted(pairs),separators=(",",":"))

def resolve(db, raw, cache):
    """Every evidenced request must identify the same single observed workspace."""
    if raw in cache:
        return cache[raw]
    key=""
    try:
        pairs=json.loads(raw)
        if encode(pairs)!=raw or not pairs:
            return ""
        for five,week in pairs:
            rows=db.execute("""select distinct account from samples where pool='codex'
                and account<>'' and five_reset between ? and ? and week_reset between ? and ?
                and ts between ? and ? limit 2""",
                (five-DRIFT,five+DRIFT,week-DRIFT,week+DRIFT,five-18000-DRIFT,five+DRIFT)).fetchall()
            if len(rows)!=1 or (key and key!=rows[0][0]):
                key=""
                break
            key=rows[0][0]
    except (TypeError,ValueError,RecursionError):
        key=""
    cache[raw]=key
    return key
