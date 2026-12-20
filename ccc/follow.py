"""Local, opt-in tracking. No model or conversation writes."""
from contextlib import closing
import re
import sqlite3
import time

from .activity import recent
from .turn_usage import completed

_PATTERN=re.compile(r"(?:codex://threads/)?([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})",re.I)


def add(store,text):
    match=_PATTERN.fullmatch(text.strip())
    if not match:
        raise ValueError("请粘贴完整的 Codex 对话链接或对话 ID。")
    tid=match[1].lower()
    with store.lock:
        if not store.get("account"):
            raise ValueError("请先刷新额度确认账户。")
        selected=dict(store.get("following"))
        if tid in selected:
            raise ValueError("已在跟踪这条对话。")
        if len(selected)>=10:
            raise ValueError("最多同时跟踪 10 条对话。")
        selected[tid]=int(time.time())
        store.set(following=selected)


def remove(store,tid):
    with store.lock:
        selected=dict(store.get("following"))
        selected.pop(tid,None)
        store.set(following=selected)
        store.activity.pop(tid,None)


def view(store):
    with store.lock:
        return [dict(store.activity.get(tid) or
                     dict(tid=tid,model="—",state="等待核对",ts=0,checked=0))
                for tid in store.get("following")]


def collect(store,watch,owner,now):
    selected=store.get("following")
    for stale in set(watch.follow_cache)-selected.keys():
        watch.follow_cache.pop(stale,None)
    if not selected or not owner:
        return
    with closing(sqlite3.connect((watch.home/"state_5.sqlite").as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        indexed={tid:(model,raw) for tid,model,raw in db.execute(
            """select id,model,rollout_path from threads where creator_account_id=? and archived=0
               and (thread_source is null or thread_source in ('user','agent_created_thread','subagent'))
               and id in ("""+",".join("?" for _ in selected)+")",(owner,*selected))}
    for tid,since in selected.items():
        model,raw=indexed.get(tid,(None,None))
        path=watch.session_file(raw,tid)
        item=dict(tid=tid,model=model or "—",state="未找到可读取的当前账户记录",ts=0,checked=now)
        batch={}
        fingerprint=None
        if path:
            try:
                stat=path.stat()
                fingerprint=(owner,path,since,model,stat.st_mtime_ns,stat.st_size)
                cached=watch.follow_cache.get(tid)
                if cached and cached[0]==fingerprint:
                    item.update(cached[1])
                else:
                    event=recent(path)
                    if event:
                        item.update(state=event["state"],ts=event["ts"])
                    else:
                        item["state"]="未见近期可识别记录"
                    if model:
                        batch=completed(path,since)
            except OSError:
                fingerprint=None
                item["state"]="本次读取失败"
        with store.lock:
            if store.get("following").get(tid)!=since:
                continue
            if batch:
                store.record_batch(tid,model,"指定会话",batch,verified_owner=owner)
            if fingerprint:
                watch.follow_cache[tid]=(fingerprint,dict(state=item["state"],ts=item["ts"]))
            else:
                watch.follow_cache.pop(tid,None)
            store.activity[tid]=item
