"""Read-only Tk view for the reset radar. No polling, side effects or windows on import."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from .clock_ui import format_dt, format_ts
from .radar_holidays import holiday_row
from .radar_spacing import merge_calendar_history, public_reset_spacing_90d
from math import ceil, isfinite
from statistics import median
from urllib.parse import urlsplit
import re
import time
import tkinter as tk
from tkinter import ttk
import webbrowser
from .typography import LABEL_INK, font as typefont

BJ = timezone(timedelta(hours=8))
KINDS = {"automatic":"临时重置", "banked":"重置卡", "signal":"待核线索",
         "regular":"例行刷新", "local":"本机观察", "unknown":"原因未核实"}
STATES = {"announced":"已预告", "confirmed":"已确认", "cancelled":"已取消",
          "signal":"待核实", "rescheduled":"已改期", "updated":"已更新"}
KFILTER = ("全部", "官方", "本机", "第三方")
HELP = ("所有时间使用北京时间。预告不等于本机到账；普通窗口到期、获得重置卡均不是临时自动重置。"
        "面板中的 24／48 小时概率来自第三方。节日观察只是日历提示，不参与概率、90 天统计、通知或续作。")
def _scalar(value):
    return str(value).strip() if isinstance(value,(str,int,float)) and not isinstance(value,bool) else ""

def _num(value):
    try:
        n=float(value)
        return n if not isinstance(value,bool) and isfinite(n) else None
    except (TypeError,ValueError,OverflowError):
        return None

def stamp(value, *, date_only=False):
    n=_num(value)
    if n is None:
        return _scalar(value) or "未公布"
    try:
        return format_ts(n,"%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M",tz=BJ)
    except (ValueError,OSError,OverflowError):
        return "未知"

def trusted_source(value):
    """Open links only on explicit user action and only on the public source allowlist."""
    if not isinstance(value,str) or len(value)>2048 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        return ""
    try:
        u=urlsplit(value)
        if u.scheme!="https" or u.username or u.password or u.port not in (None,443):
            return ""
        host=(u.hostname or "").lower()
        if host in ("x.com","twitter.com","www.x.com","www.twitter.com"):
            return value if re.fullmatch(r"/(?:OpenAI|OpenAIDevs|OpenAINewsroom|embirico|tibo_maker|thsottiaux)/status/[0-9]+/?",u.path,re.I) else ""
        if host in ("openai.com","www.openai.com","help.openai.com","status.openai.com","developers.openai.com","learn.chatgpt.com","codexradar.com","www.codexradar.com","codex.gussuriworks.com","airesetalert.com","nextreset.org"):
            return value
    except (ValueError,TypeError):
        pass
    return ""

def _period(e,now):
    start, end=e.get("starts_at"),e.get("ends_at")
    if start is None:
        return "生效时间未公布"
    prec=e.get("precision")
    if prec in ("day","date","date_only","range","window","approx","approximate") or (end is not None and end!=start):
        begin=stamp(start,date_only=prec in ("day","date","date_only"))
        return "预计 "+begin+((" 至 "+stamp(end)) if end and end!=start and prec not in ("day","date","date_only") else "")
    ahead=(_num(start) or 0)-now
    if ahead<=0 or e.get("status") not in ("announced","rescheduled","updated"):
        return stamp(start)
    mins=ceil(ahead/60)
    return f"{stamp(start)}（约 {mins//60} 小时 {mins%60} 分钟后）"

def _current_notice(e,now):
    if e.get("official") is not True or e.get("kind")!="automatic" or e.get("status") not in ("announced","rescheduled","updated"):
        return False
    bound=_num(e.get("ends_at")) or _num(e.get("starts_at"))
    if bound is not None:
        return bound>=now
    published=_num(e.get("published_at"))
    return published is not None and 0<=now-published<=86400

def _item(e,local=False):
    source="本机" if local else ("官方" if e.get("official") is True else "第三方")
    kind=KINDS.get(e.get("kind"),_scalar(e.get("kind")) or "记录")
    state=STATES.get(e.get("status"),"")
    ts=e.get("time") or e.get("confirmed_at") or e.get("published_at") or e.get("observed_at")
    explicit=_scalar(e.get("detail"))
    title=_scalar(e.get("title")) or kind
    desc=[explicit] if explicit else []
    if not local and not explicit:
        if e.get("scope"): desc.append("适用范围："+_scalar(e["scope"]))
        for label,field in (("公布","published_at"),("开始","starts_at"),("结束","ends_at"),("确认消息","confirmed_at")):
            if e.get(field) is not None:
                desc.append(label+"："+stamp(e[field],date_only=field in ("starts_at","ends_at") and e.get("precision") in ("date","day","date_only")))
    return dict(time=_scalar(e.get("date_label")) or (stamp(ts) if ts is not None else "未知"),sort_ts=_num(ts) or 0,kind=kind,
                title=title,detail="；".join(desc) or title,url=trusted_source(e.get("url") or e.get("original_url") or e.get("source_url")),
                source=source,state=state,key=_scalar(e.get("key") or e.get("id")))

def _forecast(data):
    if isinstance(data,str): return data
    sections=[]
    for k,label in (("24h","24 小时"),("7d","7 天")):
        item=(data or {}).get(k,{}) if isinstance(data,Mapping) else {}
        item=item if isinstance(item,Mapping) else {}
        p=_num(item.get("probability"))
        v="证据不足" if p is None or not 0<=p<=1 else f"{100*p:.0f}%"
        msg=f"{label}：{v}"
        if item.get("samples") is not None: msg+=f"（样本 {_scalar(item['samples'])}）"
        sections.append(msg)
    return "　｜　".join(sections)

def present(view,now=None):
    """Build captions and history without opening Tk. Accept raw events or preformatted view."""
    now=time.time() if now is None else now
    es=[e for e in (view.get("events") or ()) if isinstance(e,Mapping)]
    recent=sorted(es,key=lambda e:_num(e.get("published_at")) or 0,reverse=True)
    announced=next((e for e in recent if _current_notice(e,now)),None)
    local=view.get("local")
    local_rows=[_item(o,True) for o in local if isinstance(o,Mapping)] if isinstance(local,(list,tuple)) else []
    if isinstance(view.get("history"),(list,tuple)):
        rows=[]
        for o in view["history"]:
            if not isinstance(o,Mapping): continue
            row=_item(o,o.get("source")=="本机" or o.get("kind")=="local")
            if o.get("source") in KFILTER[1:]: row["source"]=o["source"]
            rows.append(row)
    else:
        rows=[_item(e) for e in recent if not e.get("current")]+local_rows
        rows.sort(key=lambda o:o["sort_ts"],reverse=True)
    local_rows.sort(key=lambda o:o["sort_ts"],reverse=True)
    obs=_scalar(local) or (local_rows[0]["title"]+" · "+local_rows[0]["time"] if local_rows else "尚无可核实的本机到账记录")
    public=[e for e in es if e.get("official") is True and e.get("kind")=="automatic" and e.get("status")=="confirmed"]
    # Measure spacing between *confirmations*, not fabricated delivery times.
    times=sorted(set(t for e in public if (t:=_num(e.get("confirmed_at"))) is not None))
    stat=f"已收录 {len(rows)} 条记录 · 官方确认临时重置 {len(public)} 次"
    if len(times)>1: stat+=f" · 确认消息的中位间隔 {median(b-a for a,b in zip(times,times[1:]))/86400:.1f} 天"
    status=_scalar(view.get("status")) or ("最近检查 "+stamp(view["checked_at"]) if view.get("checked_at") else "尚未检查来源")
    notice=_scalar(view.get("notice")) or (f"{announced.get('title','')} · {_period(announced,now)}" if announced else "暂无已核实的官方预告")
    sources=view.get("sources")
    if isinstance(sources,Mapping):
        incomplete=[str(k) for k,v in sources.items() if isinstance(v,str) and any(term in v for term in ("未同步","失败","超时","不可用","不可达"))]
        if incomplete:
            status+=" · "+"、".join(incomplete)+"未同步"
            if not announced and not view.get("notice"):
                notice="尚无已核实预告（来源未全部同步）"
    from_site=[e for e in es if e.get("source_name")=="CodexRadar"]
    ledger=[e for e in from_site if not e.get("current")]
    if ledger and not view.get("stats"):
        n_direct=sum(e.get("kind")=="automatic" for e in ledger)
        n_card=sum(e.get("kind")=="banked" for e in ledger)
        stat=f"CodexRadar 台账 {len(ledger)} 条 · 直接重置 {n_direct} · 重置卡 {n_card}"
    if not announced and not view.get("notice"):
        site=next((e for e in from_site if e.get("current") and e.get("kind")=="automatic"),None)
        if site:
            notice="CodexRadar（未独立核实）："+_scalar(site.get("title"))
    if ledger:
        status+=f" · CodexRadar {len(ledger)} 条"
    if view.get("local_scope") is False and not local:
        obs="尚未取得当前账号和额度池，暂不显示本机记录"
    return dict(notice=notice,local=obs,forecast=_forecast(view.get("forecast")),stats=_scalar(view.get("stats")) or stat,
                status=status,rows=rows)

def calendar_view(view, now=None):
    """Pure calendar data; a publication, expected reset and confirmation are distinct."""
    from datetime import date
    t=time.time() if now is None else now
    today=datetime.fromtimestamp(t,BJ).date()
    days={}
    resets=[]
    upcoming=[]
    def date_for(value):
        try:
            return datetime.fromtimestamp(float(value),BJ).date()
        except (TypeError,ValueError,OSError,OverflowError):
            return None
    def add(day,kind,caption,e):
        if day:
            days.setdefault(day,[]).append((kind,caption,e))
    events=merge_calendar_history(view.get("events",[]))
    completed={e.get("round_key") for e in events if e.get("kind")=="automatic" and e.get("status")=="confirmed"}
    for e in events:
        if e.get("current") or e.get("source_conflict"):
            continue
        typ,state=e.get("kind"),e.get("status")
        if typ not in ("automatic","banked"):
            continue
        if state=="confirmed":
            try: day=date.fromisoformat(e.get("date_label") or "")
            except ValueError: day=date_for(e.get("confirmed_at") or e.get("published_at"))
            if not day: continue
            kind="reset" if typ=="automatic" else "card"
            add(day,kind,"重置" if kind=="reset" else "发重置卡",e)
            if kind=="reset" and day<=today:
                resets.append(day)
        elif state in ("announced","rescheduled","updated"):
            bound=_num(e.get("ends_at")) or _num(e.get("starts_at"))
            teaser="预告 · 临时重置" if typ=="automatic" else "预告 · 重置卡"
            if bound and e.get("precision") in ("deadline","instant","approximate"):
                teaser=("预告 "+format_ts(bound,"%d日 %H:%M",tz=BJ)
                        +("前" if e.get("precision")=="deadline" else ""))
            add(date_for(e.get("published_at")),"preview",teaser,e)
            start,end=_num(e.get("starts_at")),_num(e.get("ends_at"))
            quote_id=(e.get("original_url") or "").rstrip("/").split("/")[-1]
            if typ=="automatic" and quote_id not in completed and start is not None and (end or start)>=t:
                day=date_for(end if e.get("precision")=="deadline" else start)
                caption=("临时重置 · "+format_ts(end,"%H:%M",tz=BJ)+"前"
                         if end and e.get("precision")=="deadline" else "预计临时重置")
                add(day,"expected",caption,e)
                upcoming.append((end or start,e))
    for e in view.get("local",[]) or []:
        if isinstance(e,Mapping) and e.get("kind")!="例行窗口刷新":
            add(date_for(e.get("time")),"local","本机回升",e)
    for rows in days.values():
        rows.sort(key=lambda x: ("reset","expected","preview","card","local").index(x[0]))
    selected=min(upcoming,key=lambda x:x[0])[1] if upcoming else None
    return today,days,max(resets,default=None),selected

class RadarPanel(ttk.Frame):
    """Calendar-first, read-only radar. UI callbacks never perform networking."""
    COLORS={"reset":"#67d7aa","preview":"#efbc75","expected":"#efbc75",
            "card":"#bea3f2","local":"#88b7ed","holiday":"#e6aacb"}

    def __init__(self,parent,on_refresh=None,on_notify_changed=None):
        import calendar
        from .dashboard import PANEL,LINE,INK,SOFT,BLUE,FONT
        super().__init__(parent,padding=(16,9))
        self.palette=PANEL,LINE,INK,SOFT,BLUE,FONT
        self.calendar=calendar.Calendar(firstweekday=0)
        self.raw={}
        self.today,self.events,self.latest,self.next_event=calendar_view({})
        self.year,self.month=self.today.year,self.today.month
        self.selected=self.today
        self.detail_url=""
        self._labels={}
        self.grid_columnconfigure(0,weight=1)
        self.grid_rowconfigure(3,weight=1)
        summary=ttk.Frame(self)
        summary.grid(row=0,column=0,sticky="ew",pady=(0,12))
        summary.columnconfigure((0,1,2),weight=1,uniform="radar-summary")
        for i,(key,title) in enumerate((("forecast","下一次临时重置"),("latest","最近一次重置"),("odds","重置预测 · 第三方"))):
            box=tk.Frame(summary,bg="#20272e",padx=13,pady=8,highlightthickness=1,highlightbackground=LINE)
            box.grid(row=0,column=i,sticky="nsew",padx=(0,8) if i<2 else (0,0))
            tk.Label(box,text=title,bg="#20272e",fg=LABEL_INK,font=typefont("label"),anchor="w").pack(fill="x")
            label=tk.Label(box,bg="#20272e",fg=INK,font=(FONT,15,"bold"),anchor="w",justify="left")
            label.pack(fill="x")
            self._labels[key]=label
        spacing=tk.Frame(summary,bg=PANEL)
        spacing.grid(row=1,column=0,columnspan=3,sticky="ew",pady=(7,0))
        tk.Label(spacing,text="近 90 天平均重置间隔",bg=PANEL,fg=SOFT,font=(FONT,10)).pack(side="left")
        self.spacing_value=tk.Label(spacing,bg=PANEL,fg=self.COLORS["reset"],font=(FONT,12,"bold"))
        self.spacing_value.pack(side="left",padx=(8,10))
        self.spacing_context=tk.Label(spacing,bg=PANEL,fg=SOFT,font=typefont("caption"))
        self.spacing_context.pack(side="left")
        toolbar=ttk.Frame(self)
        toolbar.grid(row=1,column=0,sticky="ew",pady=(0,5))
        self.month_label=ttk.Label(toolbar,font=(FONT,15,"bold"),width=13)
        self.month_label.pack(side="left")
        self.month_buttons=[]
        for txt,action,style in (("‹ 上个月",lambda:self._move(-1),"Calendar.TButton"),
                                 ("下个月 ›",lambda:self._move(1),"Calendar.TButton"),
                                 ("回到本月",self._home,"Primary.TButton")):
            b=ttk.Button(toolbar,text=txt,command=action,style=style)
            b.pack(side="left",padx=(0,6))
            self.month_buttons.append(b)
        from .hover_help import help_badge
        help_badge(toolbar,"重置雷达",
                   "预告不代表你的账号已到账；概率为第三方估计。节日观察不是预告。点有标记的日期查看依据。",
                   background=PANEL).pack(side="right")
        ttk.Button(toolbar,text="来源与设置",command=self._help,style="Quiet.TButton").pack(side="right",padx=5)
        if callable(on_refresh):
            ttk.Button(toolbar,text="刷新数据",command=on_refresh,style="Quiet.TButton").pack(side="right",padx=5)
        self.notify_callback=on_notify_changed
        self.notify=tk.BooleanVar(self,value=False)
        self.legend=ttk.Frame(self)
        self.legend.grid(row=2,column=0,sticky="ew",pady=(0,6))
        for k,word in (("reset","重置"),("preview","预告"),("card","发卡"),("local","本机"),("holiday","节日观察")):
            ttk.Label(self.legend,text="● "+word,foreground=self.COLORS[k]).pack(side="left",padx=(0,14))
        ttk.Label(self.legend,text="北京时间",foreground=SOFT).pack(side="right")
        self.gridview=tk.Frame(self,bg=LINE)
        self.gridview.grid(row=3,column=0,sticky="nsew")
        self.gridview.grid_columnconfigure(tuple(range(7)),weight=1,uniform="radar-day")
        self.gridview.grid_rowconfigure(tuple(range(1,7)),weight=1,uniform="radar-week")
        for col,name in enumerate("一二三四五六日"):
            tk.Label(self.gridview,text="周"+name,fg=SOFT,bg=PANEL,font=(FONT,10)).grid(row=0,column=col,sticky="ew",padx=1,pady=1,ipady=3)
        detail=ttk.Frame(self)
        detail.grid(row=4,column=0,sticky="ew",pady=(8,0))
        self.day_title=ttk.Label(detail,font=typefont("label"))
        self.day_title.pack(side="left",padx=(0,12))
        self.detail=ttk.Label(detail,foreground=SOFT)
        self.detail.pack(side="left",expand=True,fill="x")
        self.link=ttk.Button(detail,text="查看当天详情",command=self._show_day,style="Primary.TButton")
        self.link.pack(side="right")
        self.cells=[]
        for i in range(42):
            cell=tk.Button(self.gridview,text="",anchor="nw",justify="left",width=1,
                           height=1,font=(FONT,10),relief="flat",borderwidth=0,
                           padx=7,pady=3,highlightthickness=1,takefocus=True,wraplength=100)
            cell.grid(row=i//7+1,column=i%7,sticky="nsew",padx=1,pady=1)
            cell.bind("<Configure>",lambda e,w=cell:w.configure(wraplength=max(32,e.width-15)))
            self.cells.append(cell)
        self.render({})

    def _home(self):
        self.year,self.month,self.selected=self.today.year,self.today.month,self.today
        self._draw()

    def _move(self,n):
        from datetime import date
        new_year,month=divmod(self.year*12+self.month-1+n,12)
        if not 2024<=new_year<=2099:
            return
        self.year,self.month=new_year,month+1
        self.selected=date(self.year,self.month,1)
        self._draw()

    def render(self,view):
        self.raw=view
        self.today,self.events,self.latest,self.next_event=calendar_view(view)
        self.notify.set(bool(view.get("notify_enabled")))
        next_line=("预告来源不一致" if any(e.get("source_conflict") and
                  (e.get("ends_at") or 0)>=time.time() for e in view.get("events",[])) else "尚无排期")
        if self.next_event:
            e=self.next_event
            prefix="约 " if e.get("precision")=="approximate" else ""
            if e.get("precision")=="deadline":
                next_line=stamp(e.get("ends_at"))+" 前"
            else:
                next_line=prefix+stamp(e.get("starts_at"),date_only=e.get("precision") in ("day","date"))

        self._labels["forecast"].configure(text=next_line,fg=self.COLORS["preview"] if self.next_event else self.palette[2])
        odds=next((e for e in view.get("events",[]) if e.get("id")=="observatory:forecast"),{})
        values=odds.get("values",{})
        at=_num(odds.get("source_at"))
        fresh=at and 0<=time.time()-at<=21600
        line="暂无新预测"
        if fresh and all(type(values.get(k)) is int and 0<=values[k]<=100 for k in ("24h","48h")):
            line=f"24h {values['24h']}%   /   48h {values['48h']}%"
        self._labels["odds"].configure(text=line)
        spacing=public_reset_spacing_90d(view.get("events") or (),time.time())
        self.spacing_value.configure(text=spacing.caption)
        self.spacing_context.configure(text=f"{spacing.events} 次重置 · {spacing.gaps} 段间隔 · 仅已收录的完成时间")
        self._labels["latest"].configure(text=self.latest.strftime("%m 月 %d 日") if self.latest else "暂无记录")
        self._draw()

    def _draw(self):
        panel,line,ink,soft,blue,font=self.palette
        this_month=(self.year,self.month)==(self.today.year,self.today.month)
        self.month_label.configure(text=f"{self.year} 年 {self.month:02d} 月")
        self.month_buttons[2].configure(text="● 当前月份" if this_month else "回到本月",
                                        state="disabled" if this_month else "normal")
        grid=[d for week in self.calendar.monthdatescalendar(self.year,self.month) for d in week]
        last=grid[-1]
        grid.extend(last+timedelta(days=i) for i in range(1,43-len(grid)))
        for cell,day in zip(self.cells,grid):
            active=day.month==self.month
            rows=self._day_rows(day) if active else []
            kinds=list(dict.fromkeys(r[0] for r in rows))
            names=list(dict.fromkeys(r[1] for r in rows))
            today=day==self.today
            picked=day==self.selected
            text=(str(day.day)+("  今天" if today else "")) if active else f"{day.month}/{day.day}"
            if names:
                text+="\n"+" · ".join(names[:2])+(f" +{len(names)-2}" if len(names)>2 else "")
            fg=self.COLORS.get(kinds[0],ink) if kinds else (ink if active else "#94a2ae")
            bg=("#263d58" if picked else "#243949" if today else "#202a31" if rows else panel
                ) if active else "#0d1217"
            cell.configure(text=text,fg=fg,bg=bg,activeforeground=ink,activebackground="#2c3b48",
                           disabledforeground="#94a2ae", state="normal" if active else "disabled",
                           highlightbackground=blue if picked or today else bg,
                           command=lambda d=day:self._pick(d),takefocus=active)
        self._day_line()

    def _pick(self,day):
        if day.month!=self.month:
            self.year,self.month=day.year,day.month
        self.selected=day
        self._draw()

    def _day_rows(self,day):
        # Only compose annotations at paint/read time; real events win on busy days.
        rows=self.events.get(day,[])
        holiday=holiday_row(day)
        return [*rows,holiday] if holiday else rows

    def _day_line(self):
        rows=self._day_rows(self.selected)
        self.day_title.configure(text=self.selected.strftime("%m 月 %d 日"))
        self.detail.configure(text=" · ".join(dict.fromkeys(r[1] for r in rows)) if rows else "当天没有记录")
        self.link.configure(state="normal" if rows else "disabled")

    def _show_day(self):
        from .dialog_position import show_centered
        rows=self._day_rows(self.selected)
        if not rows: return
        win=tk.Toplevel(self)
        win.withdraw()
        owner=self.winfo_toplevel()
        win.transient(owner)
        win.title(self.selected.isoformat()+" · 当天详情")
        box=ttk.Frame(win,padding=12)
        box.pack(fill="both",expand=True)
        view=tk.Text(box,wrap="word",height=12,padx=8,pady=5)
        bar=ttk.Scrollbar(box,command=view.yview)
        view.configure(yscrollcommand=bar.set)
        bar.pack(side="right",fill="y")
        view.pack(side="left",fill="both",expand=True)
        for kind,caption,e in rows:
            row=_item(e,local=caption=="本机回升")
            labels=[x for x in (e.get("source_labels") or []) if x]
            evidence=" · "+" / ".join(labels) if labels else (" · 双源核对" if e.get("cross_checked") else "")
            view.insert("end",caption+" · "+row["title"]+evidence+"\n"+row["detail"]+"\n")
            if row["url"]:
                tag=f"source-{view.index('end-1c')}"
                view.insert("end","查看 2025 年活动原文 ↗\n" if kind=="holiday" else "查看原文 ↗\n",(tag,))
                view.tag_configure(tag,foreground="#88b7ed",underline=True)
                view.tag_bind(tag,"<Button-1>",lambda _,u=row["url"]:webbrowser.open(u))
            source=trusted_source(e.get("secondary_url"))
            if source and source!=row["url"]:
                tag=f"secondary-{view.index('end-1c')}"
                view.insert("end","查看交叉来源 ↗\n",(tag,))
                view.tag_configure(tag,foreground="#88b7ed",underline=True)
                view.tag_bind(tag,"<Button-1>",lambda _,u=source:webbrowser.open(u))
            view.insert("end","\n")
        view.configure(state="disabled")
        ttk.Button(win,text="关闭",command=win.destroy).pack(side="bottom",before=box,pady=(0,8))
        win.bind("<Escape>",lambda _event:win.destroy())
        show_centered(win,owner,(610,380))
        return win

    def _help(self):
        from .dialog_position import show_centered, scroll_form, wrap_to
        win=tk.Toplevel(self)
        win.withdraw()
        owner=self.winfo_toplevel()
        win.transient(owner)
        win.title("关于重置雷达")
        footer=ttk.Frame(win,padding=(14,0,14,12))
        footer.pack(side="bottom",fill="x")
        ttk.Button(footer,text="关闭",command=win.destroy).pack(side="right")
        scroll,p,canvas=scroll_form(win)
        scroll.pack(fill="both",expand=True)
        # Scale the reading measure with the fonts instead of wrapping 150–200%
        # text inside a fixed 500-pixel dialog. The shared placer still clamps
        # to this monitor and the scroll form handles short work areas.
        preferred_width=max(500,round(5.8*win.winfo_fpixels("1i")))
        measure=max(100,preferred_width-52)
        status=present(self.raw)["status"]
        for caption,style in ((HELP+"\n\n"+status,{}),
                              ("近 90 天平均间隔取自公开台账记录的实际完成时间；同一轮不重复计数，至少两次才计算。仅有确认登记日期、预告、重置卡和本机例行刷新不计入。来源可能漏记，均值不是下一次重置的预测。",{"foreground":"#a5b0b6"}),
                              ("概率来自 Reset Observatory，仅供参考；超过 6 小时不显示。",{"foreground":"#a5b0b6"})):
            entry=ttk.Label(p,text=caption,wraplength=measure,justify="left",**style)
            entry.pack(fill="x",pady=(0,8))
            wrap_to(entry,canvas,padding=28)
        ttk.Button(p,text="打开 CodexRadar",command=lambda:webbrowser.open("https://codexradar.com/en/#quota-reset")).pack(anchor="w")
        ttk.Button(p,text="打开预测来源",command=lambda:webbrowser.open("https://codex.gussuriworks.com/en")).pack(anchor="w",pady=(4,0))
        if callable(self.notify_callback):
            ttk.Checkbutton(p,text="重置预告通知",variable=self.notify,
                            command=lambda:self.notify_callback(self.notify.get())).pack(anchor="w",pady=(6,0))
        win.bind("<Escape>",lambda _event:win.destroy())
        show_centered(win,owner,(preferred_width,350),scroll=(p,canvas))
        return win
