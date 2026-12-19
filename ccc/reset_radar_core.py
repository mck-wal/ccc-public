"""Read-only reset news. A source claim is never an account receipt.

No account RPC, notification, writes, model calls or side effects at import.
All event times are Unix seconds; an announcement time is not a delivery time.
"""
from __future__ import annotations

import hashlib
import html
import math
import re
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from xml.etree import ElementTree as ET

DAY = 86400
UTC = timezone.utc
FEED = "https://learn.chatgpt.com/docs/changelog/rss.xml"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
OFFICIAL = {"learn.chatgpt.com", "developers.openai.com", "openai.com", "help.openai.com", "status.openai.com"}


def official_url(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.hostname in OFFICIAL and
                not p.username and not p.password and p.port in (None, 443))
    except (TypeError, ValueError):
        return False


def _stamp(x):
    try:
        v = float(x)
        return int(v) if math.isfinite(v) and 0 < v < 253402300799 else None
    except (ValueError, TypeError, OverflowError):
        return None


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
    def handle_data(self, s):
        self.lines.append(s)
    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "li", "div", "h2", "h3"):
            self.lines.append("\n")
    def handle_endtag(self, tag):
        if tag in ("p", "li", "div", "h2", "h3"):
            self.lines.append("\n")


def _sentences(text):
    p = _Text()
    p.feed(str(text or "")[:120000])
    p.close()
    s = html.unescape("".join(p.lines))
    return [re.sub(r"\s+", " ", v).strip(" \t-*#") for v in
            re.split(r"[\r\n]+|(?<=[.!?])\s+(?=[A-Z])", s) if v.strip()]


_NEG = re.compile(r"\b(?:if|could|might|maybe|perhaps|would|may|whether|example|rumou?r|unconfirmed|hypothetical|not|never|no|no longer|no plans?|isn't|aren't|won't|can't|cannot|didn't)\b|\?", re.I)
_CANCEL = re.compile(r"\b(?:cancelled|canceled|called off|withdrawn)\b", re.I)
_TYPE = re.compile(r"\b(banked resets?|reset cards?|global (?:usage |rate.limit )?resets?|automatic (?:usage |rate.limit )?resets?|full (?:usage |rate.limit )?resets?)\b", re.I)
_BENEFIT = re.compile(r"\b(?:will (?:be |roll out|receive|grant|issue|apply|reset)|we(?:'re| are) (?:granting|issuing|applying|resetting|rolling out)|tomorrow|scheduled (?:for|on)|rescheduled (?:for|to)|postponed (?:until|to)|you(?:'ll| will) get)\b", re.I)
_FINISHED = re.compile(r"\b(?:has (?:now |fully )?(?:completed|landed|propagated)|(?:is |now |has been |was )(?:complete[dt]?|granted|applied)|have (?:now )?reset|we(?:'ve| have) (?:now )?reset|we (?:just |have )?reset (?:the |all )?(?:codex )?(?:usage|rate limits)|are (?:now )?reset|was (?:issued|delivered))\b", re.I)
_STRONG = re.compile(r"\b(?:we (?:will |have |just )?reset|we(?:'ve|'ll) (?:now )?reset|we(?:'re| are) resetting) (?:all |the |your )*(?:codex )?(?:usage limits|rate limits|usage windows|quotas?)\b", re.I)
_SCOPE = re.compile(r"\b(?:Plus|Pro(?: \d+)?|Business(?: Premium| Standard)?|Enterprise|Edu|Go|Free)\b")


def _timing(s):
    # Only explicit unambiguous, zoned absolute timestamps yield countdowns.
    m = re.search(r"\b(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:\s*)(Z|UTC|GMT|[+-]\d\d:\d\d)\b", s, re.I)
    if m:
        try:
            dt = datetime.fromisoformat(m[1] + "T" + m[2] + ("+00:00" if m[3].upper() in ("Z", "UTC", "GMT") else m[3]))
            return int(dt.timestamp()), None, "instant"
        except ValueError:
            pass
    m = re.search(r"\b(\d{4}-\d\d-\d\d)\s*(?:\(|,)?\s*(UTC|GMT)\b", s, re.I)
    if m:
        try:
            t = int(datetime.fromisoformat(m[1]).replace(tzinfo=UTC).timestamp())
            return t, t+DAY, "day"
        except ValueError:
            pass
    return None, None, "unspecified"



def _relative_time(s, pub):
    # Anchor "tomorrow" to the author's stated fixed offset, never to the
    # viewer's computer clock. With no stated zone keep the words, don't guess.
    actual = _timing(s)
    if actual[2] != "unspecified":
        return actual
    m = re.search(r"\b(today|tomorrow)\b.*?\b(?:at\s+|around\s+)?(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?\s*(PST|PDT|UTC|GMT)\b",s,re.I)
    if m:
        relative,hh,mm,half,zn=m.groups()
        h=int(hh)
        if (half and not 1<=h<=12) or (not half and h>23):
            return actual
        if half:
            h=h%12+(12 if half.lower()=="pm" else 0)
        zone=timezone(timedelta(hours={"PST":-8,"PDT":-7,"UTC":0,"GMT":0}[zn.upper()]))
        ds=datetime.fromtimestamp(pub,zone).date()+timedelta(days=relative.lower()=="tomorrow")
        dt=datetime(ds.year,ds.month,ds.day,h,int(mm or 0),tzinfo=zone)
        return int(dt.timestamp()),None,"approximate" if re.search(r"\b(?:around|roughly|about)\b",s,re.I) else "instant"
    return actual

def classify(title, body, link, published_at, *, exact_publication=True):
    """Strict positive extraction on official release entries, not status keywords."""
    when = _stamp(published_at)
    if not when or not official_url(link):
        return []
    parts = _sentences(title) + _sentences(body)
    found = {}
    for s in parts:
        if len(s) > 1100:
            continue
        term = _TYPE.search(s)
        alternate = _STRONG.search(s)
        bank_launch = bool(re.search(r"reset banking.*one free reset at launch", s, re.I))
        if not term and not alternate and not bank_launch:
            continue
        # An explicit grant in the launch note is a banked card, never a quota refill.
        if bank_launch:
            term = term or re.search("reset banking", s, re.I)
        is_bank = bool((term and re.search(r"banked|card|banking",term[0],re.I)) or bank_launch)
        if term and term[0].lower().startswith("full") and not alternate and not is_bank:
            # Full can be the redeem action, not a promised automatic reset.
            continue
        if re.search(r"\b(?:how to|when to|when you|can redeem|using a|test case|added support for|fix(?:ed|es)?|button|command)\b", s, re.I):
            continue
        if _NEG.search(s):
            continue
        if _CANCEL.search(s):
            status = "cancelled"
        elif _FINISHED.search(s) or bank_launch:
            status = "confirmed"
        elif _BENEFIT.search(s):
            status = "announced"
        else:
            continue
        kind = "banked" if is_bank else "automatic"
        start, end, precision = (_relative_time(s,when) if exact_publication else _timing(s)) if status == "announced" else (None,None,"unspecified")
        scopes = list(dict.fromkeys(_SCOPE.findall(s)))
        # Don't quote an entire changelog in the compact row; evidence retains target sentence.
        row = dict(id="official:"+hashlib.sha256((link+"|"+kind).encode()).hexdigest()[:32],
                   kind=kind,status=status,official=True,title=("重置卡" if is_bank else "官方临时重置")+" · "+{"announced":"已预告","confirmed":"已确认","cancelled":"已撤销"}[status],
                   evidence=s[:800],source_url=link,published_at=when,published_precision="instant" if exact_publication else "day",
                   starts_at=start,ends_at=end,confirmed_at=when if status=="confirmed" else None,
                   scope="、".join(scopes) or "未说明",precision=precision)
        # Avoid promoting contradictory lines; keep the most conservative final state.
        if kind not in found or {"announced":0,"confirmed":1,"cancelled":2}[status] >= {"announced":0,"confirmed":1,"cancelled":2}[found[kind]["status"]]:
            found[kind] = row
    return list(found.values())


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _feed_items(stream, cap=900_000, count=32):
    """Bounded prefix parse. Supports a many-MB RSS without loading the whole archive."""
    parser = ET.XMLPullParser(events=("start","end")); n = spent = 0
    valid_feed = False; seen = False; previous = b""
    while spent < cap:
        chunk = stream.read(min(16*1024, cap-spent))
        if not chunk:
            parser.close()
            break
        t = (previous + chunk).upper()
        if b"<!DOCTYPE" in t or b"<!ENTITY" in t:
            raise ValueError("DTD not allowed")
        previous=t[-10:]
        parser.feed(chunk); spent += len(chunk)
        for action, node in parser.read_events():
            if not seen and action=="start":
                valid_feed = node.tag.lower()=="rss"; seen=True
                if not valid_feed:
                    raise ValueError("unexpected feed type")
            if action=="end" and node.tag=="item":
                n+=1
                try:
                    dt=parsedate_to_datetime(node.findtext("pubDate") or "")
                    if dt.tzinfo is None:
                        continue
                    t = dt.timestamp()
                except (TypeError, ValueError, OverflowError):
                    t = None
                if t:
                    yield from classify(node.findtext("title") or "", node.findtext(CONTENT) or node.findtext("description") or "", node.findtext("link") or "", t, exact_publication=(int(t)%DAY != 0))
                node.clear()
                if n>=count:
                    return
    if not seen or not valid_feed or not n:
        raise ValueError("source contained no readable release entries")


def _fetch_official():
    """Return events plus source health; never fetch a URL supplied by an event."""
    label = "OpenAI 更新日志"
    try:
        req=Request(FEED,headers={"User-Agent":"CCC-Reset-Radar/1.0","Accept":"application/rss+xml, application/xml"})
        with build_opener(_NoRedirect).open(req,timeout=6) as resp:
            events=list(_feed_items(resp))
        return events, {label:"已读取；仅覆盖此来源发布的公告"}
    except (OSError,ValueError,ET.ParseError,EOFError,HTTPException) as exc:
        return [], {label:"未同步："+type(exc).__name__}


def corroborate(primary,secondary):
    """Same original post and same time, not two separate calendar events."""
    def timing(e):
        return e.get("original_url"),e.get("published_at"),e.get("starts_at"),e.get("ends_at"),e.get("precision")
    rows={e["id"]:dict(e) for e in primary}
    for e in secondary:
        old=rows.get(e["id"])
        if not old:
            rows[e["id"]]=dict(e)
        elif timing(old)==timing(e):
            old["cross_checked"]=True
            old["secondary_url"]=e.get("source_url")
            labels=list(old.get("source_labels") or [old.get("source_name")])
            labels.extend(e.get("source_labels") or [e.get("source_name")])
            old["source_labels"]=list(dict.fromkeys(v for v in labels if v))
            if e.get("claimed_scope"):
                old["claimed_scope"]=e["claimed_scope"]
        else:
            old.update(status="signal",source_conflict=True,public_quote=True)
    return list(rows.values())

def fetch_public(full=True):
    from concurrent.futures import ThreadPoolExecutor
    from .codexradar_feed import LABEL, fetch
    from .observatory_feed import fetch as observatory, fallback
    from .aisentry_feed import fetch as aisentry
    with ThreadPoolExecutor(max_workers=3) as pool:
        one=pool.submit(observatory,_NoRedirect)
        two=pool.submit(fallback,_NoRedirect)
        three=pool.submit(aisentry,_NoRedirect)
        signal,provenance=one.result()
        extra,secondary=two.result()
        ai,ai_health=three.result()
    signal=corroborate(signal,extra)
    signal=corroborate(signal,ai)
    provenance.update(secondary)
    provenance.update(ai_health)
    if not full:
        return signal,provenance
    rows,cards,state=fetch(_NoRedirect)
    official,health=_fetch_official()
    if cards is not None:
        health["CodexRadar 当前状态"]="已同步"
    return rows+(cards or [])+official+signal, {LABEL:state,**health,**provenance}


def merge_events(existing, incoming):
    """Update by stable source/event id. Failures/empty feeds never clear history."""
    rows = {}
    for ev in (*existing,*incoming):
        if not isinstance(ev,dict) or not isinstance(ev.get("id"),str) or not ev["id"]:
            continue
        key = ev["id"]; old=rows.get(key, {})
        newer=_stamp(ev.get("revision_at")) or _stamp(ev.get("confirmed_at")) or _stamp(ev.get("published_at")) or 0
        older=_stamp(old.get("revision_at")) or _stamp(old.get("confirmed_at")) or _stamp(old.get("published_at")) or 0
        if newer < older:
            continue
        if old.get("public_quote") and not ev.get("public_quote") and ev.get("status")=="announced":
            continue
        if old.get("official") and not ev.get("official"):
            continue
        if newer==older and old.get("status") in ("confirmed","cancelled") and ev.get("status")=="announced":
            continue
        rows[key] = {**old,**ev}
    return sorted(rows.values(),key=lambda e:(_stamp(e.get("revision_at")) or _stamp(e.get("confirmed_at")) or _stamp(e.get("published_at")) or 0,e["id"]),reverse=True)



def _utc_day(value):
    if isinstance(value,datetime):
        return value.astimezone(UTC).date() if value.tzinfo else None
    if isinstance(value,date):
        return value
    if not isinstance(value,str):
        return None
    try:
        return date.fromisoformat(value)
    except (ValueError,TypeError):
        return None


def radar_forecast(events, *, coverage_days=(), now=None):
    """Walk-forward validation vs expanding base rate on nonoverlapping fully observed UTC windows.

    Target is an officially *confirmed public* automatic reset, NOT exact delivery.
    Catalogue coverage days must have verified complete reporting, not merely a
    successful RSS request. Unknown/missing days are not negative labels.
    A weak model conditions on recent public promotional activity; each origin
    sees only evidence already published & known at origin. Each scored outcome
    covers 1 or 7 days, with disjoint outcomes. Sparse evidence stays unscored.
    """
    now = _stamp(now if now is not None else time.time())
    if not now:
        raise ValueError("invalid as-of")
    days = set()
    for v in coverage_days:
        day = _utc_day(v)
        if day:
            days.add((day - date(1970,1,1)).days)
    today = now//DAY
    days={d for d in days if 0<=d<today and d>=today-730}
    confirmed = []
    signals = []
    for r in merge_events([],events):
        pub=_stamp(r.get("published_at"))
        known=_stamp(r.get("first_known_at")) or pub
        # Never assign an uncertain date to a backfilled event just because it exists today.
        if not r.get("official") or not pub or not known or known>now:
            continue
        if r.get("kind")=="automatic" and r.get("status")=="confirmed":
            cf=_stamp(r.get("confirmed_at"))
            if cf and cf<=now and cf>=pub:
                confirmed.append((cf,max(cf,known)))
        elif r.get("kind") in ("banked","signal") and r.get("status") in ("confirmed","signal"):
            signals.append(max(pub,known))
    def feature(ts):
        # Confirmations, unlike mutable announcement statuses, are dated milestones.
        return any(ts-7*DAY<=k<ts for _,k in confirmed) or any(ts-7*DAY<=k<ts for k in signals)
    out={}
    for horizon,name in [(1,"24h"),(7,"7d")]:
        windows=[]
        # A feature with missing lookback cannot be considered a negative signal.
        for end in range(today,today-730,-horizon):
            start=end-horizon
            if (all(i in days for i in range(start-7,end))
                    and not any(start*DAY <= c < end*DAY <= k for c,k in confirmed)):
                windows.append((start*DAY,end*DAY,feature(start*DAY),int(any(start*DAY<=c<end*DAY for c,_ in confirmed))))
        windows.reverse()
        raw={"probability":None,"reason":"证据不足：缺少完整的历史观察窗口","samples":len(windows),"positives":sum(x[-1] for x in windows),"validation_windows":0,"validation_events":0,
             "baseline_brier":None,"model_brier":None,"target":"官方公开确认临时重置；非个人到账概率","horizon_days":horizon}
        out[name]=raw
        if len(windows)<50 or raw["positives"]<10:
            continue
        n=pos=0; groups=[[0,0],[0,0]]; scores=[]; baseline=[]; outcomes=[]
        for a,b,feat,y in windows:
            f=int(feat)
            if n>=25 and pos>=4 and n-pos>=4 and min(g[0] for g in groups)>=5:
                p0=(pos+1)/(n+2)
                p1=(groups[f][1]+8*p0)/(groups[f][0]+8)
                scores.append((p1-y)**2); baseline.append((p0-y)**2); outcomes.append(y)
            n+=1; pos+=y; groups[f][0]+=1; groups[f][1]+=y
        nv=len(scores); raw["validation_windows"]=nv; raw["validation_events"]=sum(outcomes)
        if nv:
            raw["baseline_brier"]=sum(baseline)/nv
            raw["model_brier"]=sum(scores)/nv
        if nv<24 or min(sum(outcomes), nv-sum(outcomes))<5:
            raw["reason"]="证据不足：独立回测样本太少"
            continue
        if not all(i in days for i in range(today-7,today)):
            raw["reason"]="证据不足：最近观察不完整"
            continue
        if raw["model_brier"]>=raw["baseline_brier"]*0.95:
            raw["reason"]="回测未稳定优于历史频率，不报百分比"
            continue
        # Require improvement in both chronological halves instead of one lucky streak.
        mid=nv//2
        if sum(scores[:mid])>=sum(baseline[:mid]) or sum(scores[mid:])>=sum(baseline[mid:]):
            raw["reason"]="不同时段回测结果不一致"
            continue
        f=int(feature(now))
        if groups[f][0]<10:
            raw["reason"]="同类条件的历史样本不足"
            continue
        raw.update(probability=round((groups[f][1]+8*(pos+1)/(n+2))/(groups[f][0]+8),4),
                   reason="按最近七天是否有公开重置动态分组；滚动回测通过")
    return out
