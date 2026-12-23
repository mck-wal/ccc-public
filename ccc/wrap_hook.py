"""Optional Codex PostToolUse hook. Only IDs are inspected. No tool output is saved."""
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from contextlib import closing


def connect(path,mode):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode="+mode,uri=True,timeout=.25)
    db.execute("pragma trusted_schema=off")
    return db


def deliver(event, database, index, now):
    from ccc.closing import claim, low, PROMPT
    if event.get("hook_event_name")!="PostToolUse":
        return
    tid,turn=event.get("session_id"),event.get("turn_id")
    if not all(isinstance(x,str) and 0<len(x)<=128 for x in (tid,turn)):
        return
    with closing(connect(database,"rw")) as db:
        def current():
            cfg={k:json.loads(v) for k,v in db.execute("""select k,v from cfg where k in
               ('account','profile_user','quota','pool','paused','wrap_enabled','wrap_at','last_probe','skip_models',
               'skip_threads','only_listed','allow_threads')""")}
            q=cfg.get("quota",{})
            if (not cfg.get("wrap_enabled",True) or cfg.get("paused")
                or not cfg.get("account") or cfg["account"]!=q.get("account")
                or cfg.get("pool","codex")!=q.get("pool")
                or not 0<=now-cfg.get("last_probe",0)<=90 or not low(q,now,cfg.get("wrap_at",5))
                or tid.lower() in {x.lower() for x in cfg.get("skip_threads",[])}
                or (cfg.get("only_listed") and tid not in cfg.get("allow_threads",[]))
                or db.execute("select 1 from jobs where thread_id=? and state in ('running','sending')",(tid,)).fetchone()):
                return
            return q,cfg.get("skip_models",[]),cfg.get("profile_user","")
        snapshot=current()
        if not snapshot:
            return
        q,skip,principal=snapshot
        with closing(connect(index,"ro")) as src:
            creator="creator_user_id" if principal else "NULL"
            row=src.execute(f"""select creator_account_id,model,{creator} from threads
                        where id=? and archived=0 and (thread_source='user' or thread_source is null)""",(tid,)).fetchone()
        if row and principal:
            from ccc.workspaces import user_key
            if user_key(row[2])!=principal:
                return
        if (not row or not row[0] or not row[1] or row[1] in skip or row[1].startswith("chatgpt-web/")
                or hashlib.sha256(row[0].encode()).hexdigest()[:16]!=q["account"]):
            return
        with db:
            db.execute("begin immediate")
            if current()!=snapshot or not claim(db,q,tid,turn,now,"hook"):
                return
            db.execute("insert into events values(?,?)",(int(now),"手动会话 "+tid[-8:]+" · 已提供收尾上下文"))
        # Never promote editable user text or a tool result to developer context.
        return {"hookSpecificOutput":{"hookEventName":"PostToolUse","additionalContext":PROMPT}}


if __name__=="__main__":
    try:
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
        event=json.loads(sys.stdin.buffer.read(4194305))
        answer=deliver(event,Path(os.environ["LOCALAPPDATA"])/"CodexControlCenter"/"ccc.sqlite3",
                       Path(os.getenv("CODEX_HOME") or Path.home()/".codex")/"state_5.sqlite",time.time())
        if answer:
            print(json.dumps(answer))
    except Exception:
        pass
