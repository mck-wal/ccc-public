"""Public, read-only Reset Observatory adapter: keep publication and odds separate."""
from datetime import datetime, timedelta, timezone
from html import unescape
from http.client import HTTPException
from urllib.request import Request, build_opener
import re

URL="https://codex.gussuriworks.com/en"
LABEL="Reset Observatory"
UTC=timezone.utc

def iso(v):
    try:
        d=datetime.fromisoformat(v.replace("Z","+00:00"))
        return d if d.tzinfo else None
    except (AttributeError,ValueError):
        return None

def parse(s):
    values={}
    for hour in (24,48):
        m=re.search(rf'aria-label="Within {hour}h"[^>]*aria-valuenow="([0-9]{{1,3}})"',s)
        if m and 0<=int(m[1])<=100:
            values[str(hour)+"h"]=int(m[1])
    m=re.search(r'Last updated.{0,250}<time datetime="([^"]+)"',s,re.I|re.S)
    observed=iso(m[1]) if m else None
    out=[]
    forecast=bool(len(values)==2 and observed)
    if forecast:
        at=int(observed.timestamp())
        out.append(dict(id="observatory:forecast",source_name=LABEL,source_url=URL,kind="forecast",
                        status="forecast",official=False,source_at=at,published_at=at,values=values))
    m=re.search(r'<section aria-labelledby="tibo-activity-heading"[^>]*>(.{0,50000}?)</section>',s,re.S)
    if not m:
        if forecast: return out
        raise ValueError("No valid source content")
    post=m[1]
    author=re.search(r'href="https://x\.com/thsottiaux/status/([0-9]{6,25})"',post)
    raw=re.search(r'<blockquote\b[^>]*>(.*?)</blockquote>',post,re.S)
    dt=re.search(r'>Posted</dt>.*?<time datetime="([^"]+)"',post,re.I|re.S)
    if not dt:
        dt=re.search(r'<time datetime="([^"]+)"',post,re.I)
    when=iso(dt[1]) if dt else None
    if not (author and raw and when): return out
    msg=unescape(re.sub(r"<[^>]+>","",raw[1]))
    row=quote(author[1],msg,when)
    return out+[row] if row else out

def quote(key,msg,when,source=URL,label=LABEL):
    if re.search(r"\b(?:banked|perhaps|maybe|might|could|cancelled|canceled)\b",msg,re.I): return None
    plan=re.search(r"\b(?:global |codex )?reset (?:landing|lands?|will land) (today|tomorrow) by (\d{1,2})(?::([0-5]\d))?\s*(am|pm)\s+(PST|PDT|UTC|GMT)\b",msg,re.I)
    if not plan: return None
    relative,hh,mm,ap,tz=plan.groups()
    h=int(hh)
    if not 1<=h<=12:
        return None
    time_zone=timezone(timedelta(hours={"PST":-8,"PDT":-7,"UTC":0,"GMT":0}[tz.upper()]))
    given=when.astimezone(time_zone)+timedelta(days=relative.lower()=="tomorrow")
    given=given.replace(hour=h%12+(12 if ap.lower()=="pm" else 0),minute=int(mm or 0),second=0,microsecond=0)
    pub,end=int(when.timestamp()),int(given.timestamp())
    if 0<=end-pub<=2*86400:
        return dict(id="codexradar:preview:"+key,kind="automatic",status="announced",
                        title="临时额度重置预告",source_name=label,source_url=source,
                        original_url=f"https://x.com/thsottiaux/status/{key}",official=False,
                        public_quote=True,published_at=pub,starts_at=pub,ends_at=end,precision="deadline",
                        scope="适用账号和额度池未说明",detail=msg.strip("“” "))
    return None

def fetch(no_redirect):
    try:
        req=Request(URL,headers={"User-Agent":"CCC-Reset-Radar/1.0","Accept":"text/html"})
        with build_opener(no_redirect).open(req,timeout=6) as r:
            data=r.read(600001)
        if len(data)>600000: raise ValueError("oversize")
        rows=parse(data.decode("utf8"))
        if not rows: raise ValueError("no current data")
        return rows,{LABEL:"已同步；预测为第三方估计"}
    except (OSError,HTTPException,ValueError) as exc:
        return [],{LABEL:"同步失败 · "+type(exc).__name__}

FALLBACK="https://nextreset.org/tibo-updates/"

def fallback(no_redirect):
    """Only use fresh published announcement rows; never borrow site's historical odds."""
    try:
        req=Request(FALLBACK,headers={"User-Agent":"CCC-Reset-Radar/1.0","Accept":"text/html"})
        with build_opener(no_redirect).open(req,timeout=5) as response:
            data=response.read(450001)
        if len(data)>450000: raise ValueError("oversize")
        source=data.decode("utf8")
        out=[]
        now=datetime.now(UTC)
        matches=re.findall(r'<article id="post-([0-9]{6,25})">(.{0,8500}?)</article>',source,re.S)
        if not matches: raise ValueError("no public posts")
        for key,row in matches[:15]:
            t=re.search(r'<p class="guide-label">Announcement.{0,120}<time datetime="([^"]+)"',row,re.I|re.S)
            raw=re.search(r'<blockquote[^>]*>(.*?)</blockquote>',row,re.S)
            if not t or not raw or f'https://x.com/thsottiaux/status/{key}' not in row:
                continue
            when=iso(t[1])
            if when is None or not timedelta(0)<=now-when<=timedelta(days=2):
                continue
            msg=unescape(re.sub(r"<[^>]+>","",raw[1]))
            e=quote(key,msg,when,FALLBACK,"NextReset")
            if e and e["ends_at"]>=now.timestamp():
                out.append(e)
        return out,{"NextReset":"已核对公开预告"}
    except (OSError,HTTPException,ValueError) as exc:
        return [],{"NextReset":"同步失败 · "+type(exc).__name__}
