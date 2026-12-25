def summary(jobs, quota, paused):
    counts = {"wait": 0, "pause": 0, "check": 0, "running": 0, "sending": 0}
    resume_wait = 0
    for job in jobs or []:
        if not isinstance(job, dict):
            continue
        state = job.get("state")
        if state in counts:
            counts[state] += 1
        if state == "wait" and job.get("kind") == "resume":
            resume_wait += 1

    line = (
        f"正在执行 {counts['running'] + counts['sending']} 项｜"
        f"等待 {counts['wait']} 项（续作 {resume_wait}）｜"
        f"暂停 {counts['pause']} 项｜需核对 {counts['check']} 项"
    )
    if paused:
        line = "调度已暂停｜" + line

    def remaining(key):
        if not isinstance(quota,dict) or quota.get("state") not in ("active","blocked","idle"):
            return "待核实"
        value=quota.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return f"{max(0, min(100, 100 - value)):g}%"
        return "待核实"

    tip = (
        f"CCC｜5小时额度剩余 {remaining('five_used')}｜"
        f"周额度剩余 {remaining('week_used')}｜{line}"
    )
    return line, tip[:110]

def opening_wait_caption(q, anchor, *, enabled, paused, now, diagnostics=None):
    """An idle quota reading is never a success or a submitted request."""
    diagnostics = diagnostics or {}
    if not enabled:
        return "未开始计时 · 自动开窗关闭"
    if paused:
        return "未开始计时 · 调度暂停"
    if diagnostics.get("quota_unavailable"):
        return "当前额度未核实 · 等待重新读取"
    if q.get("state") == "blocked":
        return "未开启 · 等待额度恢复"
    if q.get("state") != "idle":
        return "等待核实五小时窗口"
    anchor = anchor if isinstance(anchor, dict) else {}
    at = anchor.get("at")
    same_pending = (
        isinstance(q.get("account"), str) and bool(q["account"])
        and anchor.get("account") == q["account"] and anchor.get("pool") == q.get("pool")
        and type(at) in (int, float) and 0 <= now - at < 18120
        and not anchor.get("confirmed_reset")
    )
    if same_pending:
        if diagnostics.get("opening_phase") == "accepted":
            return "已受理 · 等待额度确认"
        return "提交结果待核对 · 暂不重复发送"
    luna=diagnostics.get("luna_opening")
    if luna=="running":
        return "LUNA 正在接管开窗 · CCC 未提交"
    if luna in ("unknown","waiting","pipe_busy"):
        return "等待 LUNA 状态核实 · CCC 暂缓开窗"
    phase = diagnostics.get("opening_phase")
    if phase=="luna":
        return diagnostics.get("opening_detail") or "等待 LUNA 检查结束 · CCC 暂缓开窗"
    retry_at = diagnostics.get("opening_retry_at")
    if phase == "work_wait":
        return "等待业务任务的额度回读 · 未另发开窗请求"
    if phase == "retry" and type(retry_at) in (int, float) and 0 < retry_at - now <= 180:
        return "未开始计时 · 未提交，{} 秒后复查".format(max(1, int(retry_at - now + .999)))
    if phase == "preflight":
        return "未开始计时 · 提交前核对"
    return "未开始计时 · 自动开窗复查中"
