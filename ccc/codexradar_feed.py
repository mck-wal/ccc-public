"""Public CodexRadar ledger adapter. Third-party rows are never official receipts."""
from datetime import date, datetime, time, timezone, timedelta
from html.parser import HTMLParser
from http.client import HTTPException
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

URL="https://codexradar.com/en/"
LABEL="CodexRadar"
BJ=timezone(timedelta(hours=8))
MAX=5_000_000
VOID=frozenset("area base br col embed hr img input link meta param source track wbr".split())

def source_link(url):
    try:
        p=urlsplit(url)
        if (p.scheme=="https" and p.netloc.lower() in ("x.com","twitter.com")
            and re.fullmatch(r"/[A-Za-z0-9_]{1,32}/status/[0-9]{6,25}/?",p.path)):
            return f"https://x.com{p.path}"
    except ValueError:
        pass
    return None

class _Ledger(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.section=""
        self.row=None
        self.stack=[]
        self.entries=[]
        self.cards=[]
        self.saw_ledger=False
    def handle_startendtag(self,t,attrs):
        if t not in VOID:
            self.handle_starttag(t,attrs)
            self.handle_endtag(t)
    def handle_starttag(self,t,attrs):
        a=dict(attrs)
        if not self.section:
            if t=="section" and a.get("id") in ("reset-ledger","quota-reset-status"):
                self.section=a["id"]
                self.saw_ledger |= self.section=="reset-ledger"
            return
        if not self.row:
            if t=="li" and self.section=="reset-ledger" and a.get("data-ledger-event"):
                self.row=dict(attrs=a)
            elif t=="article" and self.section=="quota-reset-status" and a.get("data-qr-track"):
                self.row=dict(attrs=a)
            else:
                return
        classes=set((a.get("class") or "").split())
        field=next((k for k in ("qr-ledger-title","qr-confirm","qr-ledger-body",
                               "qr-track-headline","qr-track-detail") if k in classes),None)
        if t=="time" and a.get("datetime"):
            self.row.setdefault("dates",[]).append(a["datetime"])
        if t=="a" and a.get("href"):
            url=source_link(a["href"])
            if url:
                self.row.setdefault("links",[]).append(url)
        if t not in VOID:
            self.stack.append((t,field))
    def handle_endtag(self,t):
        if not self.stack:
            if t=="section":
                self.section=""
            return
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0]==t:
                self.stack=self.stack[:i]
                if not self.stack:
                    (self.entries if t=="li" else self.cards).append(self.row)
                    self.row=None
                return
    def handle_data(self,txt):
        if not self.row:
            return
        field=next((k for _,k in reversed(self.stack) if k),None)
        if field:
            items=self.row.setdefault(field,[])
            if sum(map(len,items))<1500:
                items.append(txt)

def compact(row,key,limit):
    return re.sub(r"\s+"," "," ".join(row.get(key,[]))).strip()[:limit]

def entry(row):
    a=row["attrs"]
    typ={"card":"banked","direct":"automatic"}.get(a.get("data-ledger-kind"))
    raw=a.get("data-ledger-event","")
    if not typ or not re.fullmatch(r"[A-Za-z0-9:_-]{1,140}",raw):
        return None
    try:
        day=date.fromisoformat(row["dates"][0])
        stamp=int(datetime.combine(day,time(),BJ).timestamp())
    except (ValueError,KeyError,IndexError,TypeError):
        return None
    if not 2024<=day.year<=2099:
        return None
    basis={"confirmation":"确认登记日","ledger":"台账日期"}.get(a.get("data-date-basis"),"网站记录日")
    confirm={"Official":"网站标注：有官方确认","Stationmaster":"网站标注：站长确认",
             "Community":"网站标注：社区确认"}.get(compact(row,"qr-confirm",34),"网站整理")
    links=row.get("links",[])
    kind="直接重置" if typ=="automatic" else "重置卡"
    return dict(id="codexradar:"+raw, kind=typ,status="confirmed",official=False,
                title=compact(row,"qr-ledger-title",155) or kind, source_url=URL+"#reset-ledger",
                original_url=links[0] if links else None, published_at=None, confirmed_at=None,
                round_key=raw[2:] if re.fullmatch(r"x:[0-9]{6,25}",raw) else None,
                linked_posts=[u.rsplit("/",1)[-1] for u in links],
                observed_at=stamp,date_label=day.isoformat(), date_basis=basis,
                detail=f"{basis} {day.isoformat()} · {confirm}。"+compact(row,"qr-ledger-body",260),
                precision="date", starts_at=None,ends_at=None,scope="",
                source_name=LABEL)

def parse(source):
    p=_Ledger()
    p.feed(source)
    p.close()
    rows=[e for row in p.entries if (e:=entry(row)) is not None]
    rows=list({e["id"]:e for e in rows}.values())[:250]
    if not p.saw_ledger or not rows:
        raise ValueError("completion ledger not found")
    cards=[]
    for row in p.cards:
        a=row["attrs"]
        track=a.get("data-qr-track")
        state=a.get("data-qr-state")
        headline=compact(row,"qr-track-headline",155)
        if not headline or track not in ("hard_reset","banked_reset") or state not in (
                "announced","scheduled","pending","upcoming","in_progress"):
            continue
        # This is the website's current status, not a verified future date.
        # Source uses human prose/post time; never convert that into a deadline.
        original=next(iter(row.get("links",[])),None)
        cards.append(dict(id="codexradar:current:"+track,
             kind="automatic" if track=="hard_reset" else "banked",
             status="announced" if state in ("announced","scheduled","upcoming") else "signal",
             official=False,title=headline,source_url=URL+"#quota-reset-status",
             original_url=original,detail=compact(row,"qr-track-detail",260),
             source_name=LABEL,precision="unspecified",current=True))
    return rows,cards

def extract_signals(source):
    """Read only the site's labeled reset posts; separate announcement from completion."""
    from html import unescape
    from .reset_radar_core import _relative_time
    pattern=re.compile(r'<li class="reset-tibo-post" data-tibo-post-id="([0-9]{6,25})" data-reset-relevance="direct">(.*?)</li>',re.S)
    out=[]
    for key,block in pattern.findall(source)[:100]:
        at=re.search(r'<time datetime="([^"]+)"',block)
        body=re.search(r'<p class="reset-tibo-post-original"[^>]*><b>[^<]*</b>(.*?)</p>',block,re.S)
        if not body:
            body=re.search(r'<p class="reset-tibo-post-preview"><b>[^<]*</b>(.*?)</p>',block,re.S)
        if not at or not body:
            continue
        msg=re.sub(r"\s+"," ",unescape(re.sub(r"<[^>]*>"," ",body[1]))).strip()[:1500]
        try:
            when=datetime.fromisoformat(at[1])
            if when.tzinfo is None:
                continue
            pub=int(when.timestamp())
        except ValueError:
            continue
        # A fulfilled event, offer description, question or hypothetical is not a preview.
        is_preview=re.search(r"\b(?:global reset (?:today|tomorrow)|(?:today|tomorrow)[, ]+(?:we|we'll) reset|reset (?:lands?|will land) by|(?:global |automatic )reset (?:is |has been )?(?:scheduled|postponed)|(?:we'll|we will) reset (?:the |your )?(?:limits?|quota))\b",msg,re.I)
        if not is_preview or re.search(r"\b(?:banked|might|perhaps|maybe|could|would|rumou?r|no plans?)\b",msg,re.I):
            continue
        start,end,precision=_relative_time(msg,pub)
        if start is not None and re.search(r"\breset (?:lands?|will land) by\b",msg,re.I):
            start,end,precision=pub,start,"deadline"
        if start is None:
            m=re.search(r"\b(?:reset lands?|reset will land) by (\d{1,2})(?::([0-5]\d))?\s*(am|pm)\s*(PST|PDT|UTC|GMT)\b",msg,re.I)
            if m:
                h,mi,half,tz=m.groups()
                if 1<=int(h)<=12:
                    zone=timezone(timedelta(hours={"PST":-8,"PDT":-7,"UTC":0,"GMT":0}[tz.upper()]))
                    dt=when.astimezone(zone).replace(hour=int(h)%12+(12 if half.lower()=="pm" else 0),
                                                    minute=int(mi or 0),second=0,microsecond=0)
                    if int(dt.timestamp())>=pub:
                        start,end,precision=pub,int(dt.timestamp()),"deadline"
        out.append(dict(id="codexradar:preview:"+key,kind="automatic",status="announced",
                        official=False,title="重置预告",source_name=LABEL,published_at=pub,
                        source_url=URL+"#tibo",original_url="https://x.com/thsottiaux/status/"+key,
                        starts_at=start,ends_at=end,precision=precision,detail=msg))
    return out


def fetch(no_redirect):
    try:
        req=Request(URL,headers={"User-Agent":"CCC-Reset-Radar/1.0","Accept":"text/html"})
        with build_opener(no_redirect).open(req,timeout=7) as r:
            data=r.read(MAX+1)
        if len(data)>MAX:
            raise ValueError("page exceeds size limit")
        source=data.decode("utf-8")
        rows,cards=parse(source)
        return rows+extract_signals(source),cards,f"同步 {len(rows)} 条公开历史"
    except (OSError,HTTPException,ValueError) as exc:
        hint=f"HTTP {exc.code}" if isinstance(exc,HTTPError) else type(exc).__name__
        return [],None,"同步失败，保留上次台账 · "+hint
