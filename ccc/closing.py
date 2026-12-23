"""Low quota steering. Reserve before I/O, never open or retry a turn."""
import math

PROMPT = ("五小时额度即将用尽，请现在收尾。不要开始新任务或扩大范围。"
          "安全完成手头必要步骤，保存当前进度，简要列出已完成、未验证、下一步和关键文件，"
          "然后结束本轮。遵守原有授权，不自动提交、推送或更改权限。")


def low(q, now, threshold):
    used, end, week = (q.get(k) for k in ("five_used", "five_reset", "week_used"))
    return (q.get("state") == "active" and type(threshold) is int and 1 <= threshold <= 25
            and type(used) in (int, float) and 100-threshold <= used < 100
            and type(week) in (int, float) and 0 <= week < 100
            and type(end) in (int, float) and math.isfinite(end) and now < end <= now + 18120)


def eligible(s, q, now):
    return (s.get("wrap_enabled") and not s.get("paused")
            and q.get("account") and q["account"] == s.get("account")
            and q.get("pool") == s.get("pool") and low(q,now,s.get("wrap_at"))
            and 0 <= now - s.get("last_probe") <= 90 and q == s.get("quota"))


def claim(db, q, tid, turn, now, state="pending"):
    end = int(q["five_reset"])
    key = (q["account"], q["pool"], tid)
    # Ignore small variations in reported reset time without merging distinct windows.
    result = db.execute("""insert or ignore into wrap_receipts(account,pool,thread,reset,turn,ts,state)
        select ?,?,?,?,?,?,? where not exists
        (select 1 from wrap_receipts where account=? and pool=? and thread=? and abs(reset-?)<=60)""",
        (*key,end,turn,int(now),state,*key,end))
    return result.rowcount == 1


def check(engine, q):
    s, now = engine.s, engine.now()
    if not eligible(s,q,now) or engine.stop.is_set():
        return
    with s.lock,s.db:
        if claim(s.db,q,"","",now,"notice"):
            msg=f"五小时额度剩余 {100-q['five_used']:g}% · 请准备收尾"
            s.alerts.append(msg)
            s.db.execute("insert into events values(?,?)",(int(now),msg))
    if not engine.owner:
        return
    connection_for=getattr(engine,"client_for",None)
    job_connection=getattr(engine,"client_for_job",None)
    jobs=[j for j in s.jobs() if j["state"]=="running" and j["account"]==q["account"]]
    for job in jobs:
        rpc=(job_connection(job) if callable(job_connection) else
             connection_for(job["kind"]) if callable(connection_for) else engine.client)
        if not rpc:
            continue
        tid,turn=job["thread_id"],job["turn_id"]
        if not tid or not turn or s.excluded(dict(job,kind="resume")):
            continue
        with s.lock:
            if s.db.execute("""select 1 from wrap_receipts where account=? and pool=? and thread=?
                       and abs(reset-?)<=60""",(q["account"],q["pool"],tid,int(q["five_reset"]))).fetchone():
                continue
        # The running client must have the same account as the isolated quota probe.
        try:
            live=rpc.call("account/rateLimits/read",{},timeout=8)
            if live.get("accountId")!=engine.owner:
                continue
            if s.get("profile_user"):
                from .workspaces import verify_bound_user
                from .quota import dispatch_available
                verify_bound_user(s,rpc.call("account/read",{"refreshToken":False},timeout=8),engine.owner,[live])
                if not dispatch_available(live,q["pool"],engine.owner):
                    continue
        except Exception:
            continue
        with s.lock,s.db:
            if (not eligible(s,q,engine.now()) or engine.stop.is_set()
                    or s.excluded(dict(job,kind="resume")) or job not in s.jobs()
                    or not claim(s.db,q,tid,turn,engine.now())):
                continue
            prompt=s.get("wrap_prompt").strip() or PROMPT
        state="unknown"
        try:
            answer=rpc.call("turn/steer",{"expectedTurnId":turn,"threadId":tid,
                    "input":[{"type":"text","text":prompt}]},timeout=12)
            if answer.get("turnId")==turn:
                state="accepted"
        except Exception:
            pass
        with s.lock,s.db:
            s.db.execute("""update wrap_receipts set state=? where account=? and pool=?
                and thread=? and reset=? and turn=?""",(state,q["account"],q["pool"],tid,int(q["five_reset"]),turn))
        s.log(f"#{job['id']} 收尾提示"+("已受理" if state=="accepted" else "未确认，避免重复发送"))
