"""Local remaining-quota series. No polling or API calls from this view."""
from bisect import bisect_left, bisect_right
from datetime import datetime
from .clock_ui import format_dt, format_ts
import math
import tkinter as tk
from tkinter import ttk

BG, INK, GRID, SOFT="#11151d","#eff4fc","#2b3649","#a4b2c8"
BLUE, VIOLET, MINT="#71b4ff","#bb9bff","#56d6ae"
FONT="Microsoft YaHei UI"
LINES=(("week",VIOLET),("five",BLUE))
ZOOM={"6 小时":21600,"24 小时":86400,"7 天":604800,"30 天":2592000,"全部":0}


def remaining(used):
    if type(used) in (int,float) and 0<=used<=100:
        return 100-used


def fmt(value):
    return "—" if value is None else f"{value:g}%"


def stamp(t,pattern="%m-%d %H:%M"):
    return format_ts(t,pattern)


def series(rows,key):
    """Split missing spans. Insert a full reset only across a verified period boundary."""
    segments,markers=[],[]
    previous=None
    for row in rows:
        t=row["ts"]
        left=remaining(row.get(key))
        if left is None:
            previous=None
            continue
        end=row.get(key+"_reset")
        if type(end) not in (int,float) or not math.isfinite(end):
            end=None
        if previous is None or t-previous[0]>300:
            segments.append([])
        else:
            last,old,limit=previous
            if limit and end and end>limit+2 and last<=limit<=t:
                if old<100:
                    # The time is the reported reset, not the first post-reset sample.
                    segments[-1].extend(((limit,old),(limit,100)))
                    markers.append(limit)
            elif limit and end and abs(end-limit)>2 and old<100 and left==100:
                # An early reset was observed, but its exact time is unknown.
                segments[-1].append((t,old))
                markers.append(t)
        segments[-1].append((t,left))
        previous=(t,left,end)
    return segments,markers


def bounds(first,last,length,right=None):
    last=max(first+1,last)
    length=min(last-first,length or last-first)
    end=last if right is None else min(last,max(first+length,right))
    return end-length,end


def thin(points,pixels):
    # Keep local peaks and troughs so zoomed-out reset jumps stay visible.
    if len(points)<max(100,2*pixels):
        return points
    stride=max(2,math.ceil(len(points)/pixels))
    out=[]
    for i in range(0,len(points),stride):
        block=points[i:i+stride]
        indices={0,len(block)-1,min(range(len(block)),key=lambda j:block[j][1]),
                 max(range(len(block)),key=lambda j:block[j][1])}
        out.extend(block[j] for j in sorted(indices))
    return out


def paint(canvas,rows,start,end,mini=False):
    canvas.delete("all")
    w=max(240,canvas.winfo_width())
    h=max(40 if mini else 130,canvas.winfo_height())
    left,right,top,bottom=(2,w-2,6,h-6) if mini else (61,w-25,18,h-48)
    span=max(1,end-start)
    def x(t):
        return left+(right-left)*(t-start)/span
    def y(percent):
        return bottom-(bottom-top)*percent/100
    if not rows and start==0 and end==1:
        if not mini:
            canvas.create_text((left+right)/2,(top+bottom)/2,text="这一时段没有额度记录",
                               fill=SOFT,font=(FONT,10))
        return left,right
    if not mini:
        for value in (100,75,50,25,0):
            canvas.create_line(left,y(value),right,y(value),fill=GRID)
            canvas.create_text(left-10,y(value),text=f"{value}%",anchor="e",fill=SOFT,font=(FONT,9))
        n=max(2,min(7,(right-left)//155))
        pattern="%m-%d\n%H:%M" if span>=86400 or stamp(start,"%d")!=stamp(end,"%d") else "%H:%M"
        for i in range(n+1):
            t=start+span*i/n
            canvas.create_text(x(t),bottom+19,anchor="w" if i==0 else "e" if i==n else "center",
                               text=stamp(t,pattern),font=(FONT,8),fill=SOFT,justify="center")
    if not rows:
        if not mini:
            canvas.create_text((left+right)/2,(top+bottom)/2,text="这一时段没有额度记录",fill=SOFT,font=(FONT,10))
        return left,right
    for key,color in LINES:
        parts,markers=series(rows,key)
        for segment in parts:
            if not segment:
                continue
            pts=thin(segment,w)
            coords=[v for t,p in pts for v in (x(t),y(p))]
            if len(coords)>=4:
                canvas.create_line(*coords,fill=color,width=1 if mini else 2,tags=(key,))
            if not mini:
                cx,cy=coords[-2:]
                canvas.create_oval(cx-2,cy-2,cx+2,cy+2,fill=color,outline=color,tags=(key,))
        if not mini:
            for t in markers:
                cx=x(t)
                canvas.create_oval(cx-4,top-4,cx+4,top+4,fill=BG,outline=color,width=2,tags=("reset",))
    return left,right


def legend(parent):
    line=tk.Frame(parent,bg="#1b2633",padx=7,pady=5)
    line.pack(fill="x",pady=(4,7))
    for color,name in [(BLUE,"五小时剩余"),(VIOLET,"每周剩余"),(SOFT,"空白表示没有连续记录")]:
        tk.Label(line,text=("●  " if color!=SOFT else "")+name,fg=color,bg=line["bg"],
                 font=(FONT,9),anchor="w").pack(side="left",padx=(0,19))
    return line


class History:
    def __init__(self,parent):
        self.rows=[]
        self.times=[]
        self.right=None
        self.drag=None
        self.widths=(67,800)
        self.plot_range=(0,1)
        self.render_token=None
        self.refresh_overview=True
        self.zoom=tk.StringVar(parent,"24 小时")
        self.selected_zoom=self.zoom.get()
        bar=ttk.Frame(parent)
        bar.pack(fill="x",pady=(0,6))
        head=ttk.Frame(parent)
        head.pack(fill="x",before=bar,pady=(0,6))
        ttk.Label(head,text="剩余额度趋势",font=(FONT,12,"bold")).pack(side="left")
        self.period=ttk.Label(head,font=(FONT,9),foreground=SOFT)
        self.period.pack(side="left",padx=(12,0))
        for label,cmd in (("回到最新",self.latest),("向后  ›",lambda:self.move(.8)),("‹  向前",lambda:self.move(-.8))):
            ttk.Button(bar,text=label,command=cmd).pack(side="right",padx=(5,0))
        combo=ttk.Combobox(bar,values=tuple(ZOOM),textvariable=self.zoom,width=9,state="readonly")
        combo.pack(side="right",padx=4)
        combo.bind("<<ComboboxSelected>>",self.change_zoom)
        ttk.Label(bar,text="显示跨度",foreground=SOFT).pack(side="right")
        legend(parent)
        self.plot=tk.Canvas(parent,height=225,bg=BG,highlightthickness=0,cursor="hand2",takefocus=True)
        self.plot.pack(fill="both",expand=True)
        self.info=ttk.Label(parent,foreground=SOFT)
        self.info.pack(fill="x",pady=6)
        self.mini=tk.Canvas(parent,bg=BG,height=51,highlightthickness=0,cursor="hand2")
        self.mini.pack(fill="x")
        self.scroll=ttk.Scrollbar(parent,orient="horizontal",command=self.scroll_to)
        self.scroll.pack(fill="x",pady=(3,4))
        self.extent=ttk.Label(parent,foreground=SOFT)
        self.extent.pack(fill="x")
        for canvas in (self.plot,self.mini):
            canvas.bind("<Configure>",self.resize)
            canvas.bind("<ButtonPress-1>",self.press)
            canvas.bind("<B1-Motion>",self.motion)
            canvas.bind("<ButtonRelease-1>",self.release)
            canvas.bind("<MouseWheel>",self.wheel)
            canvas.bind("<Shift-MouseWheel>",self.wheel)
            canvas.bind("<Left>",lambda e:self.move(-.25))
            canvas.bind("<Right>",lambda e:self.move(.25))
            canvas.bind("<End>",lambda e:self.latest())
        self.plot.bind("<Motion>",self.hover)
        self.plot.bind("<Leave>",lambda _:self.clear_hover())

    def set_rows(self,rows):
        if self.rows==rows and self.times:
            return
        self.rows=rows
        self.times=[r["ts"] for r in rows]
        self.refresh_overview=True
        self.schedule()

    def resize(self,event):
        self.refresh_overview=True
        self.schedule()

    def schedule(self):
        if self.render_token is None:
            self.render_token=self.plot.after_idle(self.draw)

    def view(self):
        if not self.times:
            return 0,1
        return bounds(self.times[0],self.times[-1],ZOOM[self.zoom.get()],self.right)

    def change_zoom(self,_event=None):
        zoom=self.zoom.get()
        if zoom!=self.selected_zoom:
            self.selected_zoom=zoom
            self.latest()

    def latest(self):
        self.right=None
        self.schedule()

    def move(self,fraction):
        a,b=self.view()
        self.seek(b+fraction*(b-a))

    def seek(self,right):
        if self.times:
            a,b=bounds(self.times[0],self.times[-1],ZOOM[self.zoom.get()],right)
            self.right=None if b>=self.times[-1] else b
            self.schedule()

    def scroll_to(self,action,n,unit=None):
        if not self.times:
            return
        a,b=self.view()
        if action=="moveto":
            self.seek(self.times[0]+float(n)*(self.times[-1]-self.times[0])+b-a)
        elif action=="scroll":
            self.move(int(n)*(.8 if unit=="pages" else .08))

    def press(self,event):
        if not self.times:
            return
        event.widget.focus_set()
        self.clear_hover()
        a,b=self.view()
        if event.widget is self.mini:
            span=self.times[-1]-self.times[0]
            scale=span/max(1,self.mini.winfo_width()-4)
            at=self.times[0]+(event.x-2)*scale
            if not a<=at<=b:
                self.seek(at+(b-a)/2)
                a,b=self.view()
        else:
            scale=-(b-a)/max(1,self.widths[1]-self.widths[0])
        self.drag=(event.x,b,scale)

    def motion(self,event):
        if self.drag:
            origin,end,scale=self.drag
            self.seek(end+(event.x-origin)*scale)

    def release(self,event):
        self.drag=None

    def wheel(self,event):
        self.move(-.12*max(-3,min(3,event.delta/120)))
        return "break"

    def clear_hover(self):
        self.plot.delete("hover")
        self.info.configure(text="左右拖动图表或下方选区查看历史，悬停查看当时的剩余额度。")

    def hover(self,event):
        if not self.times or self.drag:
            return
        a,b=self.plot_range
        l,r=self.widths
        stamp_at=a+(event.x-l)*(b-a)/max(1,r-l)
        i=bisect_left(self.times,stamp_at)
        idx=min({max(0,i-1),min(i,len(self.times)-1)},key=lambda j:abs(self.times[j]-stamp_at))
        t=self.times[idx]
        self.plot.delete("hover")
        if not a<=t<=b or abs(t-stamp_at)>max(180,(b-a)*6/max(1,r-l)):
            self.info.configure(text="此处没有采样")
            return
        x=l+(t-a)*(r-l)/(b-a)
        self.plot.create_line(x,12,x,max(55,self.plot.winfo_height()-39),dash=(3,4),fill=SOFT,tags=("hover",))
        row=self.rows[idx]
        self.info.configure(text=f"{stamp(t,'%Y-%m-%d %H:%M:%S')}      五小时剩余 {fmt(remaining(row.get('five')))}      每周剩余 {fmt(remaining(row.get('week')))}")

    def draw(self):
        self.render_token=None
        a,b=self.view()
        self.plot_range=(a,b)
        segment=self.rows[bisect_left(self.times,a):bisect_right(self.times,b)]
        self.widths=paint(self.plot,segment,a,b)
        self.clear_hover()
        self.mini.delete("selection")
        if not self.times:
            self.period.configure(text="暂无额度记录")
            self.mini.delete("all")
            self.scroll.set(0,1)
            self.extent.configure(text="")
            return
        first,last=self.times[0],max(self.times[0]+1,self.times[-1])
        if self.refresh_overview:
            paint(self.mini,self.rows,first,last,mini=True)
            self.refresh_overview=False
        self.period.configure(text=f"{stamp(a)}  至  {stamp(b)}")
        left,right=(a-first)/(last-first),(b-first)/(last-first)
        self.scroll.set(left,right)
        width=max(1,self.mini.winfo_width()-4)
        self.mini.create_rectangle(2+left*width,2,2+right*width,self.mini.winfo_height()-2,
                                   outline=MINT,width=2,tags=("selection",))
        self.extent.configure(text=f"总览    {stamp(first,'%Y-%m-%d %H:%M')}   至   {stamp(last,'%Y-%m-%d %H:%M')}     ·     共 {len(self.rows):,} 次采样")
