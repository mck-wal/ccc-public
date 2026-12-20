"""Read AI Reset Alert's public JSON used by its own site. No login or push subscription."""
import json
import re
from datetime import datetime,timezone,timedelta
from http.client import HTTPException
from urllib.request import Request,build_opener

from .observatory_feed import iso,quote
from .codexradar_feed import source_link

URL="https://airesetalert.com/"
API=URL+"api/events"
LABEL="AI 哨兵"
BJ=timezone(timedelta(hours=8))
LIMIT=1_500_000

def clean(v,n=160):
    return re.sub(r"\s+"," ",v).strip()[:n] if isinstance(v,str) else ""

def parse(data,now=None):
    if not isinstance(data,dict) or not isinstance(data.get("events"),list):
        raise ValueError("schema")
    rows=[]
    reject=0
    now=now or datetime.now(timezone.utc)
    for r in data["events"][:500]:
        if not isinstance(r,dict) or r.get("tool")!="codex":
            continue
        kind={"usage_reset":"automatic","reset_card":"banked"}.get(r.get("type"))
        key=clean(r.get("id"))
        if not kind or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}",key):
            continue
        link=URL+"reset/"+key+"/"
        stage=r.get("stage")
        posts=r.get("posts") if isinstance(r.get("posts"),list) else []
        posts=[(p,source_link(p.get("url") or "")) for p in posts[:12] if isinstance(p,dict)]
        links=[u for _,u in posts if u]
        announced=iso(r.get("announcedAt"))
        complete=iso(r.get("completedAt"))
        if stage=="scheduled" and announced and kind=="automatic":
            for post,url in posts:
                when=iso(post.get("at"))
                if not url or not when or post.get("role")!="announce" or not url.startswith("https://x.com/thsottiaux/status/"):
                    continue
                e=quote(url.split("/")[-1],clean(post.get("text"),700),when,link,LABEL)
                f=r.get("forecast") if isinstance(r.get("forecast"),dict) else {}
                bound=iso(f.get("at"))
                if not e or not bound or f.get("bound")!="before" or f.get("assumedZone") is True:
                    continue
                if int(bound.timestamp())!=e["ends_at"]:
                    reject+=1
                    continue
                if e["ends_at"]>=now.timestamp():
                    e["claimed_scope"]=clean(r.get("scope"))
                    e["source_labels"]=[LABEL]
                    rows.append(e)
                    break
        elif stage=="completed" and complete and complete<=now:
            ids=[u.rsplit("/",1)[-1] for u in links]
            date_label=complete.astimezone(BJ).date().isoformat()
            finished=next((u for p,u in posts if u and p.get("role")=="complete"),None)
            matching=key if re.fullmatch("[0-9]{6,25}",key) else None
            original=finished or (links[0] if links else None)
            rows.append(dict(id="aisentry:history:"+key,source_name=LABEL,source_url=link,
                             source_labels=[LABEL],round_key=matching,linked_posts=ids,
                             original_url=original,kind=kind,status="confirmed",official=False,
                             title=clean(r.get("title")) or ("临时重置" if kind=="automatic" else "重置卡"),
                             date_label=date_label,observed_at=int(complete.timestamp()),
                             completed_at=int(complete.timestamp()),
                             detail="AI 哨兵台账；记录时间不等于你的账号到账。"+clean(r.get("summary"),220),
                             claimed_scope=clean(r.get("scope")),precision="date"))
    if not rows:
        raise ValueError("empty Codex rows")
    return rows,reject

def fetch(no_redirect):
    try:
        req=Request(API,headers={"User-Agent":"CCC-Reset-Radar/1.0","Accept":"application/json","Cache-Control":"no-cache"})
        with build_opener(no_redirect).open(req,timeout=6) as r:
            b=r.read(LIMIT+1)
        if len(b)>LIMIT: raise ValueError("oversize")
        rows,bad=parse(json.loads(b))
        reason=f"已同步 {len(rows)} 条 Codex 记录"
        if bad: reason+=f"；拒绝 {bad} 条时间不一致的预告"
        return rows,{LABEL:reason}
    except (OSError,HTTPException,ValueError) as exc:
        return [],{LABEL:"同步失败 · "+type(exc).__name__}
