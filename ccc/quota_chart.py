"""Local remaining-quota series. No polling or API calls from this view."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import groupby
from .clock_ui import format_ts
from .typography import font
import math
import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont

BG, INK, GRID, SOFT="#11151d","#eff4fc","#2b3649","#a4b2c8"
BLUE, VIOLET, MINT="#71b4ff","#bb9bff","#56d6ae"
FONT="Microsoft YaHei UI"
LINES=(("five",BLUE),("week",VIOLET))
NAMES={"five":"五小时","week":"每周"}
WASH={"five":"#192939","week":"#272237"}
PANEL="#161c26"
TIME_INK="#ddeafb"
MAX_GAP=300
ZOOM={"6 小时":21600,"24 小时":86400,"7 天":604800,"30 天":2592000,"全部":0}


def remaining(used):
    if type(used) in (int,float) and 0<=used<=100:
        return 100-used


def fmt(value):
    return "—" if value is None else f"{value:g}%"


def stamp(t,pattern="%m-%d %H:%M"):
    return format_ts(t,pattern)


@dataclass(frozen=True)
class Reset:
    key: str
    when: float             # scheduled boundary or, for early recovery, observation
    observed: float
    before: float          # measured remaining percentages, NOT theoretical 100%
    after: float
    early: bool

    def label(self):
        kind="首次观察到恢复" if self.early else "重置"
        return (f"{NAMES[self.key]} · {stamp(self.when, '%m-%d %H:%M:%S')} {kind}  "
                f"{fmt(self.before)} → {fmt(self.after)}（+{self.after-self.before:g} 个百分点）")


def reset_epoch(row,key):
    end=row.get(key+"_reset")
    if type(end) in (int,float) and math.isfinite(end) and 0<end<253402214400:
        return end


def series_detail(rows,key):
    """Evidence is adjacent snapshots of the same quota, not the passage of time."""
    segments,events=[],[]
    previous=None
    for row in rows:
        t=row["ts"]
        left=remaining(row.get(key))
        if left is None:
            previous=None
            continue
        end=reset_epoch(row,key)
        owner=row.get("account_key") or row.get("account_id")
        if previous is None or not 0<t-previous[0]<=MAX_GAP or previous[3]!=owner:
            segments.append([])
        else:
            last,old,limit,_=previous
            if limit and end and end>max(t,limit+2) and left>old:
                normal=last<limit<=t
                early=limit>t and left==100
                if normal or early:
                    when=t if early else limit
                    segments[-1].append((when,old))
                    if when!=t:
                        segments[-1].append((when,left))
                    events.append(Reset(key,when,t,old,left,early))
        segments[-1].append((t,left))
        previous=(t,left,end,owner)
    return segments,events


def series(rows,key):
    segments,events=series_detail(rows,key)
    return segments,[e.when for e in events]


def quota_facts(row,key):
    if not row:
        return ""
    left=remaining(row.get(key))
    if left is None:
        return "未记录"
    end=reset_epoch(row,key)
    # A full idle account's reset can slide with every poll. This is not a deadline.
    if left==100:
        return f"剩余 {fmt(left)} · 已满额"
    if end and end>row["ts"]:
        return f"剩余 {fmt(left)} · 预计重置 {stamp(end)}"
    return f"剩余 {fmt(left)} · 重置时间未确认"


def bounds(first,last,length,right=None):
    last=max(first+1,last)
    length=min(last-first,length or last-first)
    end=last if right is None else min(last,max(first+length,right))
    return end-length,end


def thin(points,pixels,start=None,end=None):
    """Keep both ends and extrema within each actual horizontal screen pixel."""
    if len(points)<max(100,2*pixels):
        return points
    start=points[0][0] if start is None else start
    end=points[-1][0] if end is None else end
    scale=pixels/max(1,end-start)
    out=[]
    for _,group in groupby(points,key=lambda pt:int((pt[0]-start)*scale)):
        block=list(group)
        indices={0,len(block)-1,min(range(len(block)),key=lambda j:block[j][1]),
                 max(range(len(block)),key=lambda j:block[j][1])}
        # Reset pairs must survive even if another extreme shares this pixel.
        for j,(a,b) in enumerate(zip(block,block[1:])):
            if a[0]==b[0] and a[1]!=b[1]:
                indices.update((j,j+1))
        out.extend(block[j] for j in sorted(indices))
    return out


def trend(points, pixels_per_second):
    """Shape-preserving cubic interpolation between samples, never across jumps."""
    if not points:
        return []
    # Equal-time pairs encode exact jump edges; do not let interpolation bend them.
    out, start = [points[0]], 0
    for i in range(1, len(points) + 1):
        if i < len(points) and points[i][0] > points[i-1][0]:
            continue
        run = points[start:i]
        if start:
            out.append(run[0])
        if len(run) >= 2:
            spans = [b[0]-a[0] for a,b in zip(run,run[1:])]
            slopes = [(b[1]-a[1])/h for a,b,h in zip(run,run[1:],spans)]
            tangent = [slopes[0] if start == 0 else 0.]
            for j, (a,b) in enumerate(zip(slopes,slopes[1:])):
                if a*b <= 0:
                    tangent.append(0.)
                else:
                    w1 = 2*spans[j+1]+spans[j]
                    w2 = spans[j+1]+2*spans[j]
                    tangent.append((w1+w2)/(w1/a+w2/b))
            tangent.append(slopes[-1] if i == len(points) else 0.)
            for j, ((x0,y0),(x1,y1)) in enumerate(zip(run,run[1:])):
                h = spans[j]
                n = 1 if y0 == y1 else min(24, max(1, math.ceil(h*pixels_per_second/3)))
                lo, hi = sorted((y0,y1))
                for k in range(1,n):
                    u = k/n
                    m0,m1 = h*tangent[j],h*tangent[j+1]
                    v = y0+(y1-y0)*u*u*(3-2*u)+m0*u*(1-u)**2-m1*u*u*(1-u)
                    out.append((x0+u*h,min(hi,max(lo,v))))
                out.append((x1,y1))
        start = i
    return out


def chart_font(canvas, role, size):
    attr="quota_font_"+role
    if not hasattr(canvas,attr):
        setattr(canvas,attr,tkfont.Font(root=canvas,family=FONT,size=size,weight="bold"))
    return getattr(canvas,attr)


class Frame:
    """Two vertically separate scales share exactly the same time coordinates."""
    def __init__(self, canvas, mini=False, dated=False):
        w, h = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        s = self.scale = max(.8, canvas.winfo_fpixels("1i") / 96)
        self.w, self.h, self.mini = w, h, mini
        self.left = 2 if mini else min(w*.23, round(96*s))
        self.right = max(self.left+1, w-(2 if mini else min(w*.23, round(75*s))))
        if mini:
            self.bands = {key:(5, max(6,h-5)) for key, _ in LINES}
            self.axis_y=h
        else:
            self.axis_font=chart_font(canvas,"axis",10)
            self.label_font=chart_font(canvas,"sample",10)
            self.badge_half=self.label_font.metrics("linespace")/2+2*s
            line=self.axis_font.metrics("linespace")
            # Measure actual Tk font metrics. A percentage of canvas height
            # alone cannot reserve two lines at Windows 125%/150% DPI.
            multiline=dated and h>=2*line+4*self.badge_half+16*s
            self.axis_pattern=("%m-%d\n%H:%M" if multiline else "%m-%d" if dated else "%H:%M")
            axis=line*(2 if multiline else 1)+max(5,round(6*s))
            self.show_axis=h>=axis+28*s
            available=max(1,h-(axis if self.show_axis else 0))
            top=min(self.badge_half+1,available*.22)
            floor=available-min(4*s,available*.08)
            middle=(top+floor)/2
            gap=min((self.badge_half+1)*2,available*.24)
            self.bands={"five":(top,middle-gap/2),"week":(middle+gap/2,floor)}
            self.axis_y=available+max(1,s)

    def x(self, t, start, end):
        return self.left+(t-start)*(self.right-self.left)/max(1,end-start)

    def y(self, key, pct):
        top,bottom=self.bands[key]
        return bottom-(bottom-top)*pct/100


def sample_at(times, at, seconds_per_pixel):
    """Only snap to a real nearby sample. A long unobserved gap has no value."""
    if not times:
        return None
    i=bisect_left(times,at)
    candidates=[j for j in (i,i-1) if 0<=j<len(times)]
    j=min(candidates,key=lambda j:abs(times[j]-at))
    if times[j]==at:
        return j
    radius=3*seconds_per_pixel
    if times[0]<at<times[-1] and times[i]-times[i-1]<=MAX_GAP:
        return j
    # Keep isolated points selectable at subpixel timestamps without falsely
    # showing one while the user points into the visible middle of an outage.
    return j if abs(times[j]-at)<=max(.65*seconds_per_pixel,min(30,radius)) else None


class Probe:
    """One reusable canvas overlay; both overall history and window details use it."""
    def __init__(self, canvas):
        self.canvas=canvas
        self.font=chart_font(canvas,"sample",10)
        self.pointer=None
        self.shown=None
        canvas.bind("<Motion>",self.motion,add="+")
        canvas.bind("<Leave>",self.leave,add="+")

    def update(self, rows, start, end, frame):
        self.rows,self.start,self.end,self.frame=rows,start,end,frame
        self.times=[row["ts"] for row in rows]
        self.shown=None
        self.show(self.pointer)

    def motion(self, event):
        if event.state & 0x100:  # dragging the history viewport
            return
        self.pointer=event.x
        self.show(event.x)

    def leave(self, _event=None):
        self.pointer=None
        self.show(None)

    def show(self, pointer):
        canvas,f=self.canvas,self.frame
        hover=pointer is not None and f.left<=pointer<=f.right
        spp=max(1,self.end-self.start)/max(1,f.right-f.left)
        idx=(sample_at(self.times,self.start+(pointer-f.left)*spp,spp)
             if hover else len(self.times)-1 if self.times else None)
        state=(hover,idx)
        if state==self.shown:
            return
        self.shown=state
        canvas.delete("quota-probe")
        report=getattr(canvas,"quota_report",None)
        facts=getattr(canvas,"quota_sample",None)
        if facts:
            facts(self.rows[idx] if idx is not None else None)
        if idx is None:
            if report:
                report("此处没有采样" if hover and self.rows else "")
            return
        row=self.rows[idx]
        t=row["ts"]
        x=f.x(t,self.start,self.end)
        if hover:
            canvas.create_line(x,f.bands["five"][0],x,f.bands["week"][1],
                               fill="#78869a",dash=(2,4),tags=("quota-probe","quota-cursor"))
        if report:
            report(("选中采样　" if hover else "区间内末次采样　")+stamp(t,"%Y-%m-%d %H:%M:%S"))
        for key,color in LINES:
            val=remaining(row.get(key))
            if val is None:
                # Missing is neither 0% nor the last known value. Keep this text
                # out of the data region so it cannot suggest a sample position.
                top,bottom=f.bands[key]
                canvas.create_text((f.right+f.w)/2,(top+bottom)/2,
                                   text="未记录",fill=TIME_INK,font=font("caption"),
                                   tags=("quota-probe","quota-unknown-"+key))
                continue
            cy=f.y(key,val)
            self.badge(key,color,x,cy,fmt(val))

    def badge(self,key,color,x,y,text):
        c,f=self.canvas,self.frame
        s=f.scale
        half_h=self.font.metrics("linespace")/2+2*s
        width=self.font.measure(text)+16*s
        # In the right gutter by default; flip before the canvas edge on narrow layouts.
        gap=9*s
        left=x+gap if x+gap+width<=f.w-2 else x-gap-width
        left=max(2,min(left,f.w-width-2))
        right=left+width
        center=max(half_h+1,min(f.h-half_h-1,y))
        tags=("quota-probe","quota-badge-"+key)
        c.create_line(x,y,min(right,max(left,x)),center,fill=color,width=max(1,s),tags=tags)
        radius=max(1,min(half_h,width/2))
        c.create_line(left+radius,center,right-radius,center,width=round(2*radius),
                      capstyle="round",fill=WASH[key],tags=tags)
        c.create_text((left+right)/2,center,text=text,fill=color,font=self.font,
                      tags=tags+("quota-value-"+key,))
        r=3.4*s
        c.create_oval(x-r,y-r,x+r,y+r,fill=color,outline=BG,width=max(1,s),tags=tags+("quota-point-"+key,))


def reset_marks(canvas,events,key,color,frame,start,end):
    """Per-lane reset lines, most recent readable labels win when zoomed out.

    The accompanying picker keeps every event, including overlapping labels.
    """
    if not events:
        return
    left,right,s=frame.left,frame.right,frame.scale
    top,bottom=frame.bands[key]
    font=chart_font(canvas,"marker",9)
    next_left=right+10*s
    last_x=None
    for event in reversed(events):
        x=frame.x(event.when,start,end)
        if last_x is not None and last_x-x<2*s:
            continue
        last_x=x
        tags=("reset","reset-"+key)
        canvas.create_line(x,top,x,bottom,fill=color,dash=(3,3),width=max(1,s),tags=tags)
        y=frame.y(key,event.after)
        radius=3*s
        canvas.create_oval(x-radius,y-radius,x+radius,y+radius,fill=BG,outline=color,
                           width=max(1,s),tags=tags)
        label=("观察恢复 " if event.early else "重置 ")+stamp(event.when,"%H:%M")
        width=font.measure(label)
        tx=max(left,min(x+4*s,right-width))
        if right-left>=width and tx+width+4*s<=next_left:
            label_h=font.metrics("linespace")
            # On a short viewport reserve the first strip INSIDE the band.
            # An opaque backing separates the time from the quota curve.
            ly=top-label_h-1*s if top>=label_h+1*s else top+2*s
            canvas.create_rectangle(tx-1,ly,tx+width+1,ly+label_h,fill=BG,outline="",tags=tags)
            canvas.create_text(tx,ly,anchor="nw",text=label,font=font,fill=color,
                               tags=tags+("reset-label",))
            next_left=tx


def paint(canvas,rows,start,end,mini=False,*,context_events=None):
    canvas.delete("all")
    span=max(1,end-start)
    dated=not mini and (span>=86400 or stamp(start,"%m-%d")!=stamp(end,"%m-%d"))
    frame=Frame(canvas,mini,dated)
    w,h,s=frame.w,frame.h,frame.scale
    left,right=frame.left,frame.right
    # Window-detail inputs can contain boundary samples outside the selected interval.
    if rows and (rows[0]["ts"]<start or rows[-1]["ts"]>end):
        rows=[row for row in rows if start<=row["ts"]<=end]
    if not rows:
        if not mini:
            canvas.create_text(w/2,h/2,text="这一时段没有额度记录",fill=SOFT,font=(FONT,10))
            if getattr(canvas,"quota_resets",None):
                canvas.quota_resets([e for e in context_events or () if start<=e.when<=end])
            if hasattr(canvas,"quota_probe"):
                canvas.quota_probe.update([],start,end,frame)
        return left,right
    if not mini:
        for key,color in LINES:
            top,bottom=frame.bands[key]
            canvas.create_rectangle(left,top,right,bottom,outline="",fill=PANEL)
            canvas.create_text(5*s,(top+bottom)/2,text=NAMES[key],anchor="w",fill=color,font=(FONT,10,"bold"))
            for v in (0,50,100):
                y=frame.y(key,v)
                canvas.create_line(left,y,right,y,fill=GRID,dash=(2,5) if v==50 else ())
                if v in (0,100) and bottom-top > 2*frame.axis_font.metrics("linespace")+2*s:
                    canvas.create_text(left-4*s,y,text=f"{v}%",anchor="e",fill=TIME_INK,font=font("axis"))
        pattern=frame.axis_pattern
        spacing=max(135*s,frame.axis_font.measure("下午 12:00")+26*s)
        n=max(1,min(7,int((right-left)//spacing))) if frame.show_axis else -1
        for i in range(n+1):
            t=start+span*i/n
            canvas.create_text(frame.x(t,start,end),frame.axis_y,
                               anchor="nw" if i==0 else "ne" if i==n else "n",
                               text=stamp(t,pattern),font=frame.axis_font,fill=TIME_INK,justify="center",
                               tags=("quota-axis-time",))
    found=[]
    for key,color in LINES:
        parts,events=series_detail(rows,key)
        for segment in parts:
            pts=trend(thin(segment,max(1,int(right-left)),start,end),(right-left)/span)
            coords=[v for t,p in pts for v in (frame.x(t,start,end),frame.y(key,p))]
            if len(coords)>=4:
                if not mini:
                    floor=frame.bands[key][1]
                    canvas.create_polygon(coords[0],floor,*coords,coords[-2],floor,
                                          fill=WASH[key],outline="",tags=("quota-area",))
                canvas.create_line(*coords,fill=color,width=1 if mini else max(2,2*s),
                                   capstyle="round",joinstyle="round",tags=(key,"quota-trend"))
            elif coords:
                cx,cy=coords
                r=1 if mini else max(1.6,1.6*s)
                canvas.create_oval(cx-r,cy-r,cx+r,cy+r,fill=color,outline="",tags=(key,"quota-isolated"))
        if not mini:
            if context_events is not None:
                events=[ev for ev in context_events if ev.key==key and start<=ev.when<=end]
            reset_marks(canvas,events,key,color,frame,start,end)
            found.extend(events)
    if not mini:
        if getattr(canvas,"quota_resets",None):
            canvas.quota_resets(sorted(found,key=lambda e:e.when,reverse=True))
        if not hasattr(canvas,"quota_probe"):
            canvas.quota_probe=Probe(canvas)
        canvas.quota_probe.update(rows,start,end,frame)
    return left,right


def legend(parent):
    note=ttk.Label(parent,text="曲线是剩余额度，断线是缺测；彩色竖虚线表示采样确认的重置或恢复。",
                   foreground=TIME_INK,font=(FONT,10))
    note.pack(anchor="w",pady=(2,5))
    return note


class Readout:
    """One stable, responsive readout for both the overview and single-window chart."""
    def __init__(self,parent,canvas):
        box=self.box=ttk.Frame(parent)
        box.pack(fill="x",pady=(5,2))
        self.time=ttk.Label(box,font=(FONT,11,"bold"),foreground=INK)
        self.time.pack(fill="x")
        lane=ttk.Frame(box)
        lane.pack(fill="x",pady=(2,3))
        self.parts={}
        for i,(key,color) in enumerate(LINES):
            lane.columnconfigure(i,weight=1,uniform="quota-fact")
            label=ttk.Label(lane,foreground=color,font=(FONT,10),anchor="nw",justify="left")
            label.grid(row=0,column=i,sticky="nw",padx=(0,6))
            self.parts[key]=label
        lane.bind("<Configure>",lambda e:[x.configure(wraplength=max(100,e.width//2-12))
                                          for x in self.parts.values()])
        events=ttk.Frame(box)
        events.pack(fill="x")
        self.heading=ttk.Label(events,text="区间重置",font=(FONT,10,"bold"),foreground=TIME_INK)
        self.heading.pack(side="left",padx=(0,8))
        self.picker=ttk.Combobox(events,state="disabled",width=1,font=(FONT,10))
        self.picker.pack(side="left",fill="x",expand=True)
        self.events=None
        self.update_events([])
        self.update_row(None)
        canvas.quota_report=lambda status:self.time.configure(text=status)
        canvas.quota_sample=self.update_row
        canvas.quota_resets=self.update_events

    def update_row(self,row):
        for key,_ in LINES:
            self.parts[key].configure(text=f"{NAMES[key]}　{quota_facts(row,key)}" if row else "")

    def update_events(self,events):
        if self.events==events:
            return
        self.events=events
        labels=[e.label() for e in events]
        prev=self.picker.get()
        self.heading.configure(text=f"区间重置 · {len(events)} 次")
        self.picker.configure(values=labels,state="readonly" if events else "disabled")
        self.picker.set(prev if prev in labels else labels[0] if labels else "没有采样证实的重置")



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
        self.period=ttk.Label(head,font=(FONT,11,"bold"),foreground=TIME_INK)
        self.period.pack(side="left",padx=(12,0))
        for label,cmd in (("回到最新",self.latest),("向后  ›",lambda:self.move(.8)),("‹  向前",lambda:self.move(-.8))):
            ttk.Button(bar,text=label,command=cmd).pack(side="right",padx=(5,0))
        combo=ttk.Combobox(bar,values=tuple(ZOOM),textvariable=self.zoom,width=9,state="readonly")
        combo.pack(side="right",padx=4)
        combo.bind("<<ComboboxSelected>>",self.change_zoom)
        ttk.Label(bar,text="显示跨度",foreground=SOFT).pack(side="right")
        self.key=legend(parent)
        self.plot=tk.Canvas(parent,height=225,bg=BG,highlightthickness=0,cursor="hand2",takefocus=True)
        compact=[None]
        def reflow(event):
            if event.widget is not parent:
                return
            small=event.height < 445*max(.8,parent.winfo_fpixels("1i")/96)
            if compact[0]==small:
                return
            compact[0]=small
            if small:
                # The scrollbar still exposes the whole range on small displays.
                head.pack_forget()
                bar.pack_configure(pady=(0,3))
                self.key.pack_forget()
                self.mini.pack_forget()
            else:
                head.pack(fill="x",before=bar,pady=(0,6))
                bar.pack_configure(pady=(0,6))
                self.key.pack(fill="x",anchor="w",pady=(2,5),after=bar)
                self.mini.pack(side="bottom",fill="x",after=self.scroll)
        parent.bind("<Configure>",reflow,add="+")
        self.readout=Readout(parent,self.plot)
        self.info=self.readout.time
        self.mini=tk.Canvas(parent,bg=BG,height=29,highlightthickness=0,cursor="hand2")
        self.scroll=ttk.Scrollbar(parent,orient="horizontal",command=self.scroll_to)
        self.extent=ttk.Label(parent,foreground=TIME_INK,font=(FONT,10,"bold"))
        # Allocate real footer space before the elastic drawing surface. Pack's
        # default top-down layout otherwise silently unmaps the timestamp at
        # the app's minimum height, even though the chart could shrink instead.
        self.readout.box.pack_forget()
        self.extent.pack(side="bottom",fill="x")
        self.scroll.pack(side="bottom",fill="x",pady=(2,1))
        self.mini.pack(side="bottom",fill="x")
        self.readout.box.pack(side="bottom",fill="x",pady=(3,1))
        self.plot.pack(fill="both",expand=True)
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

    def set_rows(self,rows):
        if self.rows==rows and self.times:
            return
        self.rows=rows
        self.times=[r["ts"] for r in rows]
        self.events=tuple(ev for key,_ in LINES for ev in series_detail(rows,key)[1])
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
        probe=getattr(self.plot,"quota_probe",None)
        if probe:
            probe.leave()

    def draw(self):
        self.render_token=None
        a,b=self.view()
        self.plot_range=(a,b)
        segment=self.rows[bisect_left(self.times,a):bisect_right(self.times,b)]
        self.widths=paint(self.plot,segment,a,b,context_events=getattr(self,"events",()))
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
