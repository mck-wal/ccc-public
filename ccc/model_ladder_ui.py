"""Native CCC benchmark browser. No login, prompt, quota call or Tk I/O from workers."""
from __future__ import annotations

import math
import queue
import threading
import webbrowser
from datetime import datetime
import tkinter as tk
from tkinter import ttk, font as tkfont
from urllib.parse import urlsplit

from .clock_ui import format_dt
from .dashboard import BG, PANEL, LINE, INK, SOFT, BLUE, GREEN, GOLD
from .typography import font

TABS = ("综合", "编程", "推理", "视觉理解", "写作")
CATEGORIES = {"coding":"编程", "code":"编程", "reasoning":"推理", "vision":"视觉理解", "writing":"写作", "general":"综合"}
ALL = "全部厂商"


def numeric(value):
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError, OverflowError):
        return None


def format_value(value, unit="", digits=1):
    v = numeric(value)
    if v is None:
        return "未提供"
    text=f"{v:.{digits}f}"
    return (text.rstrip("0").rstrip(".") if digits else text) + unit


def metric_label(unit):
    return {"index":"ECI 指数", "rating":"Arena 评分"}.get(unit, "得分率")


def local_clock(value):
    try:
        if isinstance(value, (int, float)):
            return format_dt(datetime.fromtimestamp(value))
        if isinstance(value, str) and len(value) == 10:
            return value
        return format_dt(datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone())
    except (ValueError, OverflowError, OSError):
        return "未提供"


def ranked_rows(rows, provider=ALL, query=""):
    query = query.strip().casefold()
    def matches(r):
        return ((provider == ALL or provider == r.get("provider"))
                and (not query or query in " ".join(str(r.get(k) or "") for k in
                    ("model","provider","effort","configuration")).casefold()))
    return sorted((r for r in rows if matches(r)),key=lambda r:(
        r.get("rank", 0), numeric(r.get("score")) is None,-(numeric(r.get("score")) or 0),str(r.get("model")),str(r.get("id"))))


def toggle(selection, model_id):
    if model_id in selection:
        return [i for i in selection if i != model_id]
    return [*selection,model_id] if len(selection)<2 else list(selection)


def clipped(value, pixels, measure):
    text = str(value or "—")
    if measure(text) <= pixels:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo+hi+1)//2
        if measure(text[:mid]+"…") <= pixels:
            lo = mid
        else:
            hi = mid-1
    return text[:lo]+"…"


def txt(parent,value="",role="body",fg=INK,bg=PANEL,**kw):
    return tk.Label(parent,text=value,fg=fg,bg=bg,font=font(role),anchor="w",justify="left",**kw)


def _fetch_worker(refresh, source, mailbox):
    """Never touch a Tk object or capture the frame on this thread."""
    try:
        snapshot=refresh(source=source)
        if not snapshot or not snapshot.get("rows"):raise ValueError("empty")
        mailbox.put((source,snapshot,True))
    except Exception:
        mailbox.put((source,None,False))


class ModelLadder(tk.Frame):
    def __init__(self, parent, api=None):
        super().__init__(parent,bg=BG)
        if api is None:
            from . import model_ladder as api
        self.api = api
        self.scale = max(0.8, self.winfo_fpixels("1i")/96)
        self.dx = lambda x: round(x*self.scale)
        self.rh = self.dx(56)
        self.cache, self.pending, self.latest_error = {},set(),{}
        self.mail,self.poll_id,self.paint_id = queue.Queue(),None,None
        self.source,self.snap,self.ranked,self.selected,self.active = None,{},[],[],0
        self.first,self.remainder,self.compact,self.window = 0,0,None,None
        self.bodyfont = tkfont.Font(self,font=font("body"))
        self.subfont = tkfont.Font(self,font=font("caption"))
        self.category = tk.StringVar(self,value=TABS[0])
        self.provider,self.query = tk.StringVar(self,value=ALL),tk.StringVar(self)
        self.status = tk.StringVar(self)
        self.columnconfigure(0,weight=1)
        self.rowconfigure(3,weight=1)
        top = tk.Frame(self,bg=BG); top.grid(row=0,column=0,sticky="ew",pady=(0,7))
        self.tabs = {}
        for cat in TABS:
            btn=ttk.Button(top,text=cat,width=8 if cat=="视觉理解" else 5,command=lambda c=cat:self.select_category(c))
            btn.pack(side="left",padx=(0,3)); self.tabs[cat]=btn
        self.fetch_btn=ttk.Button(top,text="更新榜单",command=self.fetch)
        self.fetch_btn.pack(side="right")
        bar=tk.Frame(self,bg=PANEL,padx=7,pady=6);bar.grid(row=1,column=0,sticky="ew")
        bar.columnconfigure(3,weight=1)
        self.provider_box=ttk.Combobox(bar,textvariable=self.provider,values=[ALL],state="readonly",width=10)
        self.provider_box.grid(row=0,column=0,sticky="w",padx=(0,8))
        txt(bar,"搜索",role="label").grid(row=0,column=2,padx=(8,4))
        ttk.Entry(bar,textvariable=self.query,width=12).grid(row=0,column=3,sticky="ew")
        self.compare_btn=ttk.Button(bar,text="对比 (0/2)",command=self.show_compare)
        self.compare_btn.grid(row=0,column=4,padx=(8,0))
        title=tk.Frame(self,bg=BG);title.grid(row=2,column=0,sticky="ew",pady=(9,5))
        self.heading=txt(title,role="section",bg=BG);self.heading.pack(side="left")
        self.count=txt(title,role="caption",fg=SOFT,bg=BG);self.count.pack(side="right")
        self.body=tk.Frame(self,bg=BG);self.body.grid(row=3,column=0,sticky="nsew");self.body.rowconfigure(0,weight=1);self.body.columnconfigure(0,weight=1)
        left=tk.Frame(self.body,bg=PANEL);left.grid(row=0,column=0,sticky="nsew")
        self.scroll=ttk.Scrollbar(left,orient="vertical",command=self.scroll_to)
        self.scroll.pack(side="right",fill="y")
        self.gridview=tk.Canvas(left,bg=PANEL,bd=0,highlightthickness=1,highlightcolor=BLUE,highlightbackground=LINE,takefocus=1)
        self.gridview.pack(side="left",fill="both",expand=True)
        self.side=tk.Frame(self.body,bg=PANEL,padx=10,pady=8)
        self.details = self._detail_text(self.side)
        self.foot=txt(self,"",role="caption",fg=SOFT,bg=BG)
        self.foot.grid(row=4,column=0,sticky="ew",pady=(6,0))
        last=tk.Frame(self,bg=BG);last.grid(row=5,column=0,sticky="ew")
        self.info=txt(last,role="caption",fg=SOFT,bg=BG,textvariable=self.status)
        self.info.pack(side="left",fill="x",expand=True)
        self.source_btn=ttk.Button(last,text="来源与口径",command=self.show_method)
        self.source_btn.pack(side="right")
        self.provider_box.bind("<<ComboboxSelected>>",lambda e:self.filter_rows())
        self.query.trace_add("write",lambda *_:self.filter_rows())
        self.body.bind("<Configure>",self.layout)
        for seq in ("<Configure>","<FocusIn>","<FocusOut>"):
            self.gridview.bind(seq,lambda e:self.schedule_paint())
        self.gridview.bind("<Button-1>",self.click)
        for key in ("Up","Down","Prior","Next","Home","End","space","Return"):
            self.gridview.bind("<"+key+">",self.key)
        for key in ("<MouseWheel>","<Button-4>","<Button-5>"):
            self.gridview.bind(key,self.wheel)
        self.bind("<Destroy>",self.close,add="+")
        self.select_category(TABS[0])

    def close(self,e):
        if e.widget is self:
            for ident in (self.poll_id,self.paint_id):
                if ident: self.after_cancel(ident)
            self.poll_id=self.paint_id=None

    def select_category(self,category):
        self.category.set(category)
        self.source=next((k for k,v in self.api.SOURCES.items() if CATEGORIES.get(v["category"],v["category"])==category),None)
        for c,b in self.tabs.items():
            b.configure(style="Primary.TButton" if c==category else "Quiet.TButton")
        self.selected=[];self.provider.set(ALL);self.query.set("")
        if self.source and self.source not in self.cache:
            try:self.cache[self.source]=self.api.load_cached(source=self.source) or {}
            except (ValueError,OSError):self.cache[self.source]={}
        self.apply_snapshot()

    def apply_snapshot(self):
        self.snap=self.cache.get(self.source) or {}
        spec=self.api.SOURCES.get(self.source,{})
        self.heading.configure(text=self.snap.get("title") or spec.get("title") or (self.category.get()+"天梯"))
        rows=self.snap.get("rows") or []
        self.selected=[i for i in self.selected if any(r["id"]==i for r in rows)]
        providers=sorted({r["provider"] for r in rows if r.get("provider")})
        self.provider_box.configure(values=[ALL,*providers])
        if self.provider.get() not in providers:self.provider.set(ALL)
        self.fetch_btn.configure(text="正在更新…" if self.pending else ("更新榜单" if rows else "获取榜单"),
            state="disabled" if not self.source or self.pending else "normal")
        self.source_btn.configure(state="normal" if self.source else "disabled")
        date=self.snap.get("newest_date") or ""
        dt=local_clock(self.snap.get("updated_at"))
        self.foot.configure(text=((f"公开数据集版本：{date}　｜　获取时间：{dt}　｜　官网榜单可能更新更快。" if self.snap.get("unit")=="rating" else
                                  f"最新{self.snap.get('date_kind','记录日期')}：{date or '未提供'}　｜　快照时间：{dt}") if rows else "未测不记零分；不同测试的成绩不混排。"))
        self.status.set(self.latest_error.get(self.source,"") or ("仅在点击获取或更新时访问公开榜单。" if self.source else "此维度尚无已接入的可比数据。"))
        self.filter_rows()

    def fetch(self):
        source=self.source
        if not source or self.pending:return
        self.pending.add(source);self.latest_error.pop(source,None);self.apply_snapshot()
        threading.Thread(target=_fetch_worker,args=(self.api.refresh,source,self.mail),
                         daemon=True,name="CCC-ladder-fetch").start()
        if self.poll_id is None:self.poll_id=self.after(100,self.poll)

    def poll(self):
        self.poll_id=None
        while True:
            try:src,snap,ok=self.mail.get_nowait()
            except queue.Empty:break
            self.pending.discard(src)
            if ok:
                self.cache[src]=snap;self.latest_error.pop(src,None)
                for k in tuple(self.cache):
                    if k!=src:
                        try:self.cache[k]=self.api.load_cached(source=k) or self.cache[k]
                        except (ValueError,OSError):pass
                        if src.startswith("epoch_") and k.startswith("epoch_"): self.latest_error.pop(k,None)
            else:self.latest_error[src]="更新失败，仍显示上次快照。" if self.cache.get(src) else "暂时无法取得榜单，请稍后重试。"
            self.apply_snapshot()
        if self.pending:self.poll_id=self.after(100,self.poll)

    def filter_rows(self):
        self.ranked=ranked_rows(self.snap.get("rows",[]),self.provider.get(),self.query.get())
        self.first=self.active=0
        self.places=[]
        for i,r in enumerate(self.ranked):
            self.places.append(r.get("rank") or (self.places[-1] if i and r.get("score")==self.ranked[i-1].get("score") else i+1))
        self.count.configure(text=f"{len(self.ranked)} 条测试配置" if self.snap else "")
        self.schedule_paint();self.detail_update()

    def layout(self,event):
        self.foot.configure(wraplength=max(200,event.width-15))
        self.info.configure(wraplength=max(150,event.width-self.dx(160)))
        compact=event.width<self.dx(900)
        if compact==self.compact:return
        self.compact=compact
        if compact:self.side.grid_forget()
        else:
            self.side.grid(row=0,column=1,sticky="ns",padx=(8,0))
        self.schedule_paint()

    def visible(self):return max(1,(self.gridview.winfo_height()-self.dx(35))//self.rh)

    def scroll_to(self,mode,value,*kind):
        if mode=="moveto": n=round(float(value)*len(self.ranked))
        else:n=self.first+int(value)*(self.visible() if kind and kind[0]=="pages" else 1)
        self.first=min(max(0,n),max(0,len(self.ranked)-self.visible()))
        self.schedule_paint()

    def wheel(self,event):
        if getattr(event,"num",None) in (4,5): n=-3 if event.num==4 else 3
        else:
            self.remainder+=int(getattr(event,"delta",0));n=-int(self.remainder/120)*3;self.remainder+=40*n
        self.scroll_to("scroll",n,"units");return "break"

    def key(self,e):
        if not self.ranked:return "break"
        if e.keysym in ("space","Return"):
            self.pick(self.active);return "break"
        d={"Down":1,"Up":-1,"Prior":-self.visible(),"Next":self.visible(),"End":len(self.ranked),"Home":-len(self.ranked)}.get(e.keysym,0)
        self.active=max(self.first,min(self.active,self.first+self.visible()-1))
        self.active=min(len(self.ranked)-1,max(0,self.active+d))
        self.first=min(self.first,self.active) if self.active<self.first else max(self.first,self.active-self.visible()+1)
        self.schedule_paint();return "break"

    def click(self,e):
        self.gridview.focus_set()
        if e.y>=self.dx(35):self.pick(self.first+(e.y-self.dx(35))//self.rh)

    def pick(self,n):
        if not 0<=n<len(self.ranked):return
        self.active=n;mid=self.ranked[n]["id"]
        new=toggle(self.selected,mid)
        if mid not in self.selected and len(self.selected)==2:
            self.status.set("最多同时比较两项；先点已选行取消，再选择另一项。")
        else:
            self.selected=new
            if self.status.get().startswith("最多"):self.status.set("点击模型行可勾选或取消对比。")
        self.detail_update();self.schedule_paint()

    def schedule_paint(self):
        if self.paint_id is None:self.paint_id=self.after_idle(self.paint)

    def paint(self):
        self.paint_id=None
        v=self.gridview;v.delete("all")
        w=v.winfo_width();h=v.winfo_height()
        if w<20 or h<20:return
        rows=self.ranked;vis=self.visible();l=len(rows)
        self.first=min(self.first,max(0,l-vis))
        self.scroll.set(self.first/max(1,l),min(1,(self.first+vis)/max(1,l)))
        px=self.dx;hdr=px(35);x=px(66);bar=max(x+px(84),int(w*.59));end=w-px(87)
        def text(x,y,msg,fill=INK,f=None,anchor="w"):
            v.create_text(x,y,text=msg,fill=fill,font=f or self.subfont,anchor=anchor)
        v.create_rectangle(0,0,w,hdr,fill="#222e39",outline="")
        text(px(10),hdr/2,"排名",SOFT);text(x,hdr/2,"模型 / 测试配置",SOFT)
        if end>bar+px(18):text(bar,hdr/2,metric_label(self.snap.get("unit")),SOFT)
        text(w-px(13),hdr/2,"对比",SOFT,anchor="e")
        if not rows:
            msg=("暂无匹配：请调整筛选条件。" if self.snap else "暂无本地快照，点击「获取榜单」。") if self.source else "暂无可比数据，不参与排名。"
            text(w//2,h//2,msg,SOFT,self.bodyfont,"center");return
        for idx,r in enumerate(rows[self.first:self.first+vis+1],self.first):
            y=hdr+(idx-self.first)*self.rh
            if y>=h:break
            selected=r["id"] in self.selected
            col=GREEN if selected else BLUE
            v.create_rectangle(0,y,w,y+self.rh,fill="#20373b" if selected else (PANEL if idx%2==0 else "#1b222a"),outline="")
            text(px(12),y+self.rh*.35,str(self.places[idx]),SOFT)
            if r.get("tier"):text(px(12),y+self.rh*.74,clipped(r["tier"],px(49),self.subfont.measure),SOFT)
            width=max(px(24),(bar if end>bar+px(18) else end)-x-px(10))
            text(x,y+self.rh*.34,clipped(r.get("model"),width,self.bodyfont.measure),INK,self.bodyfont)
            field=" · ".join(str(a) for a in (r.get("provider"),r.get("effort"),r.get("configuration") if r.get("configuration")!=r.get("model") else None) if a)
            text(x,y+self.rh*.73,clipped(field,width,self.subfont.measure),SOFT)
            score=numeric(r.get("score"))
            if score is not None and end>bar+px(18):
                cy=y+self.rh*.5
                v.create_rectangle(bar,cy-px(3),end,cy+px(3),fill=LINE,outline="")
                v.create_rectangle(bar,cy-px(3),bar+(end-bar)*max(0,min(score,self.snap.get("axis_max",100)))/self.snap.get("axis_max",100),cy+px(3),fill=col,outline="")
            text(w-px(36),y+self.rh*.5,format_value(score,"%" if self.snap.get("unit")=="percent" else "",2),INK,anchor="e")
            bx=w-px(17);by=y+self.rh*.5
            v.create_rectangle(bx-px(6),by-px(6),bx+px(6),by+px(6),outline=col if selected else SOFT,fill=col if selected else "")
            if selected:v.create_line(bx-px(4),by,bx-px(1),by+px(3),bx+px(4),by-px(4),fill=BG,width=2)
            if idx==self.active and v.focus_get()==v:v.create_line(2,y+1,2,y+self.rh-1,fill=BLUE,width=2)
            v.create_line(0,y+self.rh-1,w,y+self.rh-1,fill=LINE)

    def _detail_text(self,parent):
        txt(parent,"同屏对比",role="section").pack(fill="x",pady=(4,6))
        matrix=tk.Frame(parent,bg=LINE)
        cells=[]
        for row,name in enumerate(("项目","成绩","不确定性")):
            line=[]
            for col,value in enumerate((name,"A","B") if row==0 else (name,"—","—")):
                color=SOFT if col==0 else (GREEN if col==1 else BLUE)
                cell=txt(matrix,value,role="label" if row==0 else "table",fg=color,
                         bg="#22303a" if row==0 else PANEL,padx=4,pady=3)
                cell.grid(row=row,column=col,sticky="nsew",padx=(0,1),pady=(0,1))
                line.append(cell)
            cells.append(line)
        matrix.columnconfigure(1,weight=1,uniform="value")
        matrix.columnconfigure(2,weight=1,uniform="value")
        frame=tk.Frame(parent,bg=PANEL);frame.pack(fill="both",expand=True)
        text=tk.Text(frame,width=27,height=8,bg=PANEL,fg=INK,wrap="word",relief="flat",
                     font=font("body"),highlightthickness=0,padx=2,pady=4)
        scroll=ttk.Scrollbar(frame,command=text.yview);text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y");text.pack(side="left",fill="both",expand=True)
        for tag,col,spec in (("name",GREEN,font("section")),("muted",SOFT,font("caption")),("value",INK,font("body"))):
            text.tag_configure(tag,foreground=col,font=spec,spacing3=3)
        text._matrix, text._cells, text._detail_body=matrix,cells,frame
        return text

    def write_details(self,widget):
        widget.configure(state="normal");widget.delete("1.0","end")
        def add(s,tag="value"):widget.insert("end",str(s)+"\n",tag)
        selected=[r for mid in self.selected for r in self.snap.get("rows",[]) if r["id"]==mid]
        if not selected:
            add("点击榜单中的两行，比较同一测试下的具体配置。","muted")
            if self.snap:add("当前测试","name");add(str(self.snap.get("method") or "同源同口径比较。"))
        unit=self.snap.get("unit")
        indexed=unit in ("index","rating")
        metric=metric_label(unit)
        if selected:
            widget._matrix.pack(before=widget._detail_body,fill="x",pady=(0,5))
            widget._cells[1][0].configure(text=metric)
            widget._cells[2][0].configure(text="来源区间" if indexed else "标准误¹")
            for ix in range(2):
                r=selected[ix] if ix<len(selected) else {}
                value=format_value(r.get("score"),"" if indexed else "%",2) if r else "待选"
                error="—"
                if indexed and r.get("ci_low") is not None and r.get("ci_high") is not None:
                    error=f"{format_value(r['ci_low'])}–{format_value(r['ci_high'])}"
                elif not indexed and r.get("stderr_pct") is not None:
                    error=format_value(r["stderr_pct"],"",2)
                widget._cells[1][ix+1].configure(text=value)
                widget._cells[2][ix+1].configure(text=error)
        else:widget._matrix.pack_forget()
        if len(selected)==2:
            a,b=(numeric(r.get("score")) for r in selected)
            if a is not None and b is not None:
                add(("得分相同。" if abs(a-b)<1e-8 else f"{'A' if a>b else 'B'} 高 {abs(a-b):.2f} "+("评分点。" if unit=="rating" else ("指数点。" if indexed else "个百分点。")))+"只比较本项测试。")
            add("速度 / 成本　来源未提供","muted")
            add("")
        for n,r in enumerate(selected):
            add(f"{'AB'[n]}　{r['model']}","name")
            add(str(r.get("provider") or "未提供")+" · "+str(r.get("effort") or "推理强度未提供"),"muted")
            if r.get("configuration") and r["configuration"]!=r.get("model"):add(r["configuration"],"muted")
            add(metric+"　"+format_value(r.get("score"),"" if indexed else "%",2))
            if unit=="rating":
                add(f"榜单名次　第 {r['rank']} 名　·　{r['votes']:,} 票","muted")
            if r.get("ci_low") is not None and r.get("ci_high") is not None:
                add(f"来源区间　{format_value(r['ci_low'])} 至 {format_value(r['ci_high'])}","muted")
            if numeric(r.get("stderr_pct")) is not None:
                add("标准误　"+format_value(r["stderr_pct"]," 个百分点",2),"muted")
            if n==0 and len(selected)==1:add("速度 / 成本　未提供","muted")
            if r.get("date"):add(self.snap.get("date_kind","记录日期")+"　"+str(r["date"]),"muted")
            add("")
        if selected and not indexed:add("¹ 标准误单位：百分点。","muted")
        widget.configure(state="disabled")

    def detail_update(self):
        self.compare_btn.configure(text=f"对比 ({len(self.selected)}/2)")
        self.write_details(self.details)
        if self.window is not None and self.window.winfo_exists():self.write_details(self.popup_text)

    def show_compare(self):
        if self.window is not None and self.window.winfo_exists():
            self.window.lift();return
        self.window=tk.Toplevel(self);self.window.withdraw();self.window.title("模型配置对比")
        self.popup_text=self._detail_text(self.window);self.write_details(self.popup_text)
        from .dialog_position import show_centered
        show_centered(self.window,self.winfo_toplevel(),size=(self.dx(490),self.dx(500)))

    def show_method(self):
        source=self.api.SOURCES.get(self.source,{})
        if not source:return
        win=tk.Toplevel(self);win.withdraw();win.title("来源与评分口径");win.configure(bg=PANEL)
        block=tk.Text(win,width=58,height=12,wrap="word",bg=PANEL,fg=INK,
                      font=font("body"),borderwidth=0,padx=14,pady=12)
        block.pack(fill="both",expand=True)
        url=source.get("url") or ""
        block.insert("1.0","\n\n".join(str(p) for p in (source.get("title"),self.snap.get("method") or source.get("method") or "在同一个来源、测试和指标内排名，不和其他榜单相加。",self.foot.cget("text"),"速度和成本不计入排名，来源未提供时不估算。快照由 CCC 从公开数据整理。",self.snap.get("attribution",""),self.snap.get("license_url",""),self.snap.get("data_url",""),url,("独立参考："+source["reference_title"]+"。评分标准不同，不合并排名。" if source.get("reference_title") else "")) if p))
        block.configure(state="disabled")
        if urlsplit(url).scheme=="https":
            links=ttk.Frame(win);links.pack(pady=8)
            ttk.Button(links,text="原榜网页 ↗",command=lambda:webbrowser.open(url)).pack(side="left",padx=3)
            if source.get("reference_url"):
                from .model_ladder import ARENA_DATA_URL
                ttk.Button(links,text="原始数据 ↗",command=lambda:webbrowser.open(ARENA_DATA_URL)).pack(side="left",padx=3)
                ttk.Button(links,text="独立参考 ↗",command=lambda:webbrowser.open(source["reference_url"])).pack(side="left",padx=3)
        from .dialog_position import show_centered
        show_centered(win,self.winfo_toplevel())
