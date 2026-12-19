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
