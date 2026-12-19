"""Independent read-only reset radar; never dispatches tasks or redeems resets."""
from datetime import datetime, timezone, timedelta
from .clock_ui import format_dt, format_ts
from pathlib import Path
from threading import RLock, Thread
from collections import deque
from time import time, monotonic
import json
import logging
import math
import os

BEIJING=timezone(timedelta(hours=8))
INTERVAL=180
FULL_INTERVAL=900
LOG=logging.getLogger(__name__)

def fmt(t):
    return format_ts(t,"%m-%d %H:%M",tz=BEIJING) if t else ""

def finite(v):
    return type(v) in (int,float) and math.isfinite(v)

def event_time(e):
    a,b=e.get("starts_at"),e.get("ends_at")
    if not a:
        return "官方未给具体时间"
    if e.get("precision")=="deadline" and b:
        return f"北京时间 {fmt(b)} 前"
    if b and b!=a:
        return f"北京时间 {fmt(a)} 至 {fmt(b)}"
    return f"北京时间 {fmt(a)}"

class ResetRadar:
    def __init__(self,path, *, now=time, tick=monotonic, source=None):
        self.path=Path(path)
        self.now,self.tick,self.source=now,tick,source
        self.lock=RLock()
        self.alerts=deque(maxlen=20)
        self.next_poll=0
        self.next_full=0
        self.worker=None
        self.state={"events":[],"observations":{},"local":[],"sources":{},"checked_at":0,
                    "notify_enabled":True,"notified":[]}
        self.error=""
        try:
            saved=json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(saved,dict) or any(k in saved and type(saved[k]) is not type(v)
                                                for k,v in self.state.items()):
                raise ValueError("radar state schema")
            self.state.update({k:saved[k] for k in self.state if k in saved})
        except FileNotFoundError:
            pass
        except (OSError,ValueError):
            self.error="雷达缓存无法读取，待重新同步"

    def _save(self):
        temp=self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.state,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
        os.replace(temp,self.path)

    def set_notify(self,value):
        with self.lock:
            self.state["notify_enabled"]=bool(value)
            if not value:
                self.alerts.clear()
            try:
                self._save()
            except OSError:
                self.error="雷达设置未保存"

    def refresh(self,force=False):
        with self.lock:
            now=self.tick()
            if self.worker and self.worker.is_alive():
                return False
            if now<self.next_poll and not force:
                return False
            # Manual refresh is allowed, but repeated clicks never hammer sources.
            if force and self.next_poll and now<self.next_poll-INTERVAL+30:
                return False
            self.next_poll=now+INTERVAL
            full=force or now>=self.next_full
            if full:
                self.next_full=now+FULL_INTERVAL
            self.worker=Thread(target=self._poll,args=(full,),daemon=True,name="ccc-reset-radar")
            self.worker.start()
            return True

    def _poll(self,full=True):
        from .reset_radar_core import fetch_public,merge_events
        try:
            incoming,sources=self.source() if self.source else fetch_public(full)
            now=int(self.now())
            with self.lock:
                old={e["id"]:e for e in self.state["events"]}
                previous=self.state["events"]
                if sources.get("CodexRadar 当前状态")=="已同步":
                    previous=[e for e in previous if not (e.get("source_name")=="CodexRadar" and e.get("current"))]
                merged=merge_events(previous,incoming)
                pending=[]
                marked=set(self.state["notified"])
                completed={e.get("round_key") for e in merged if e.get("kind")=="automatic" and e.get("status")=="confirmed"}
                for e in merged:
                    if (e.get("original_url") or "").rstrip("/").split("/")[-1] in completed:
                        continue
                    if not (e.get("official") or e.get("public_quote")) or e.get("kind")!="automatic":
                        continue
                    prior=old.get(e["id"],{})
                    status=e.get("status")
                    starts,ends=e.get("starts_at"),e.get("ends_at")
                    if status not in ("announced","cancelled"):
                        continue
                    if status=="cancelled" and (not prior or prior.get("status")!="announced"):
                        continue
                    published=e.get("published_at") or 0
                    fresh=bool(published and 0<=now-published<=86400)
                    upcoming=bool((ends or starts) and (ends or starts)>=now)
                    if not (fresh or (status=="announced" and upcoming)):
                        continue
                    if status=="announced" and (ends or starts) and not upcoming:
                        continue
                    key=json.dumps([e["id"],status,starts,ends,e.get("scope")],ensure_ascii=False)
                    if key in marked:
                        continue
                    marked.add(key)
                    self.state["notified"].append(key)
                    if self.state["notify_enabled"]:
                        revised=prior and (prior.get("starts_at"),prior.get("ends_at"),prior.get("scope"))!=(starts,ends,e.get("scope"))
                        label="官方取消重置" if status=="cancelled" else "重置时间更新" if revised else "重置预告"
                        if not e.get("official"):
                            label+="（公开转录）"
                        elif status!="cancelled":
                            label="官方"+label
                        scope=e.get("scope") or "适用范围未公布"
                        when=event_time(e) if status!="cancelled" else ""
                        pending.append(f"{label}：{when} {scope}。请到重置雷达查看来源。")
                self.state.update(events=merged,sources={**self.state["sources"],**sources},checked_at=now)
                self.state["notified"]=self.state["notified"][-300:]
                self._save()  # persist dedup keys before asking the tray to notify
                self.alerts.extend(pending)
                self.error=""
        except Exception:
            LOG.warning("Reset radar refresh failed",exc_info=True)
            with self.lock:
                self.error="雷达刷新失败，保留上次记录"

    def drain_alerts(self):
        with self.lock:
            items=list(self.alerts)
            self.alerts.clear()
            return items

    def observe(self,q,now):
        """Called only after the existing probe has verified account and quota pool."""
        a,p=q.get("account"),q.get("pool")
        if not isinstance(a,str) or not a or not isinstance(p,str) or not p or q.get("state")=="unknown":
            return
        with self.lock:
            seen=self.state["observations"]
            changed=False
            for name,title in (("five","五小时"),("week","周额度")):
                used,end=q.get(name+"_used"),q.get(name+"_reset")
                if not finite(used) or not 0<=used<=100:
                    continue
                end=int(end) if finite(end) and 0<end<4102444800 else None
                key=json.dumps((a,p,name),ensure_ascii=False)
                old=seen.get(key)
                if old and old["at"]>=now:
                    continue
                seen[key]={"used":used,"end":end,"at":now}
                changed=True
                if not old or old["used"]-used<1:
                    continue
                within=bool(old["end"] and now<old["end"]-120)
                scheduled=bool(old["end"] and old["at"]<old["end"]<=now)
                kind="额度提前回升" if within else "例行窗口刷新" if scheduled else "额度回升（原因未核实）"
                detail=f"已用 {old['used']:g}% → {used:g}%；{fmt(old['at'])} 至 {fmt(now)} 间发生。"
                if within:
                    detail+="仅确认额度回升，不推断为官方临时重置。"
                self.state["local"].append({"key":f"{name}:{now}","time":now,"kind":kind,
                    "title":f"{title} · {kind}","detail":detail,"account":a,"pool":p})
            if changed:
                self.state["local"]=self.state["local"][-360:]
                self.state["observations"]=dict(sorted(seen.items(),key=lambda i:i[1]["at"])[-100:])
                try:
                    self._save()
                except OSError:
                    self.error="本机历史未保存"

    def view(self,account="",pool=""):
        from .reset_radar_core import radar_forecast
        with self.lock:
            events=[dict(e) for e in self.state["events"]]
            local=[{k:v for k,v in e.items() if k not in ("account","pool")}
                   for e in self.state["local"] if e.get("account")==account and e.get("pool")==pool]
            sources=dict(self.state["sources"])
            checked=self.state["checked_at"]
            enabled=self.state["notify_enabled"]
            busy=bool(self.worker and self.worker.is_alive())
            status=self.error
        if not status:
            status="正在检查公开来源…" if busy else f"上次检查（北京时间） {fmt(checked)}" if checked else "尚未检查公开来源"
        # Individual public entries do not establish that the missing days were event-free.
        return dict(events=events,local=local,local_scope=bool(account and pool),sources=sources,
                    checked_at=checked,notify_enabled=enabled,status=status,minute=int(self.now()//60),
                    forecast=radar_forecast(events,now=int(self.now())))
