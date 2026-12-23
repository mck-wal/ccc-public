"""Windowless session/turn cards for the usage viewport.

This scene owns only Canvas primitives bearing its unique tag. It never moves
a child HWND, scrolls the Canvas, or calls update()/update_idletasks(). Logical
rows have stable ids. Scrolling translates the retained primitives in one Tcl
call; entering/leaving rows alone are drawn/evicted.
"""
from bisect import bisect_right
from functools import lru_cache
import tkinter as tk
from tkinter import font as tkfont

from .typography import font as typefont, PRIMARY_INK, SECONDARY_INK, LABEL_INK, TIME_INK
from .fee_layout import wrap_lines
from .token_display import compact, exact
from .token_pricing import summarize_prices
from .usage_charts import number, usage_status_label

BG, CARD, BORDER, TRACK = "#10151a", "#1a2128", "#34414d", "#26323d"
FG, MUTED, LABEL = PRIMARY_INK, SECONDARY_INK, LABEL_INK
BLUE, GREEN, ORANGE, PURPLE = "#a1cffa", "#98d7b8", "#f0bb89", "#cdb4ed"
COMMAND_BG = "#233749"


class UsageSessionScene:
    """One paint surface. Coordinates use Tk logical pixels, never screen DPI.

    set_data accepts the currently presented slice and an optional authoritative
    conversation pricing callback (whole conversation, not just visible turns).
    paint(top,width,height,y_origin,x_origin) projects [top,top+height) to the
    point x_origin,y_origin on canvas. The host owns navigation and the data.
    Locally handled inputs never synthesize mouse/wheel events or steal focus.
    """
    def __init__(self, canvas, on_action):
        self.canvas, self.on_action = canvas, on_action
        self.tag = "ccc-usage-%x" % id(self)
        self._control_tag = self.tag+"-control"
        self._fonts = {r: tkfont.Font(root=canvas, font=typefont(r))
                       for r in ("caption", "label", "section")}
        self._fit = lru_cache(maxsize=3072)(self._fit_uncached)
        self._money_lines = lru_cache(maxsize=512)(self._money_lines_uncached)
        self._line = max(f.metrics("linespace") for f in self._fonts.values())+4
        self._width = None
        self._rows, self._ends, self._positions = [], [], {}
        self._live, self._actions, self._groups = {}, {}, {}
        self._serial, self._cursor_before, self._active = 0, None, None
        self._screen = None
        self._price_cache, self._turn_cache = {}, {}
        self._bindings = []
        self.sessions = ()
        self.first_session_key = None
        self.expanded, self.limits = set(), {}
        self.remaining, self.merge_children, self.price_for = 0, True, None
        # A shared Canvas also hosts the rest of the dashboard. Scope pointer
        # bindings to our own actionable items, keyboard to this focused region.
        for ev, fn in (("<Button-1>", self._click), ("<Button-3>", self._copy),
                       ("<Enter>", self._enter), ("<Leave>", self._leave)):
            canvas.tag_bind(self._control_tag, ev, fn)
        for ev, fn in (("<Tab>",lambda e:self._tab(e,1)),
                       ("<Shift-Tab>",lambda e:self._tab(e,-1)),
                       ("<Return>",self._enter_key), ("<space>",self._enter_key),
                       ("<Control-c>",self._copy_key), ("<FocusOut>",self._blur)):
            self._bindings.append((ev, canvas.bind(ev, fn, add="+")))

    def set_data(self, sessions, expanded=(), limits=None, *, price_for=None,
                 merge_children=True, remaining=0):
        self.clear()
        self.sessions = tuple(sessions)
        self.first_session_key = self.sessions[0]["key"] if self.sessions else None
        self.expanded, self.limits = set(expanded), dict(limits or {})
        self.price_for, self.merge_children = price_for, merge_children
        self.remaining = max(0,int(remaining))
        self._price_cache.clear()
        self._turn_cache.clear()
        self._width = None

    def _price(self, session):
        key = session["key"]
        if key not in self._price_cache:
            self._price_cache[key] = (self.price_for(session) if self.price_for else
                ("当前筛选 · API 参考费用", summarize_prices(session.get("rows", ())), None))
        return self._price_cache[key]

    def _fit_uncached(self, role, text, width):
        font = self._fonts[role]
        if width <= 1: return ""
        if font.measure(text) <= width: return text
        if font.measure("…") > width: return ""
        lo,hi = 0,len(text)
        while lo < hi:
            mid=(lo+hi+1)//2
            if font.measure(text[:mid]+"…") <= width: lo=mid
            else: hi=mid-1
        return text[:lo]+"…"

    def _money_lines_uncached(self, text, role, width):
        return wrap_lines(text, width, self._fonts[role].measure)

    def _fee_lines(self, s, width):
        scope, report, subtotal = self._price(s)
        value = report[0].label
        return (self._money_lines(value, "label", int((width-30)/self._cols)-8),
                self._money_lines("筛选内 "+subtotal[0].label, "caption", width-34) if subtotal else ())

    def _cost_lines(self,s,width):
        scope, report, subtotal = self._price(s)
        lines = [(part,"label",GREEN) for part in
                 self._money_lines(f"{scope}  {report[0].label}","label",width-36)]
        lines.append((f"已估 {report[0].known:,}/{report[0].seen:,} 轮 · 仅计本机已收录数据","caption",MUTED))
        if subtotal is not None:
            p = subtotal[0]
            lines.extend((part,"caption",TIME_INK) for part in
                         self._money_lines(f"筛选内 {p.label}（已估 {p.known:,}/{p.seen:,} 轮）","caption",width-36))
        return lines

    def _turn_fee_lines(self,s,j,width):
        price_key = (s["key"],j)
        if price_key not in self._turn_cache:
            self._turn_cache[price_key] = summarize_prices((s["rows"][j],))[0].label
        return self._money_lines(self._turn_cache[price_key], "label", int((width-34)/self._cols)-10)

    def measure(self, width):
        width=max(1,int(width))
        if width==self._width: return self._ends[-1] if self._ends else 0
        self.clear()
        self._width=width
        unit=self._line
        usable=max(1,width-36)
        tile_min=max(125,self._fonts["caption"].measure("整段会话 · API 参考费用")+10)
        self._cols=4 if usable>=tile_min*4 else (2 if usable>=tile_min*2 else 1)
        self._legend_cols=3 if usable>=self._fonts["caption"].measure("非缓存输入")*3+36 else 1
        self._rows,self._ends,self._positions=[],[],{}
        y=0
        def add(kind,key,index,height,identity=None):
            nonlocal y
            ident=(kind,key,index if identity is None else identity)
            self._positions[ident]=len(self._rows)
            self._rows.append((ident,kind,key,index,y,height));y+=height;self._ends.append(y)
        for sidx,session in enumerate(self.sessions):
            key=session["key"]
            fee_lines, subtotal_lines = self._fee_lines(session,width)
            extra_lines = len(fee_lines)-1 + max(0, len(subtotal_lines)-1)
            add("session",key,sidx,(5+8//self._cols+6//self._legend_cols+extra_lines)*unit+47, "")
            if key not in self.expanded:continue
            add("price",key,sidx,(len(self._cost_lines(session,width))+1)*unit+22,"")
            items=session.get("rows",())
            n=min(len(items),max(0,int(self.limits.get(key,12))))
            for j in range(n):
                row=items[j]
                add("turn",key,(sidx,j),(len(self._turn_fee_lines(session,j,width))+16//self._cols)*unit+28,
                    str(row.get("turn") or row.get("turn_id") or j))
            if n<len(items): add("more-turns",key,sidx,unit+22,"")
        if self.remaining:add("more-sessions",None,None,unit+22,"")
        return y

    def anchor(self,top):
        i=bisect_right(self._ends,top)
        return (self._rows[i][0],top-self._rows[i][4]) if i<len(self._rows) else None

    def restore(self,anchor,fallback=0):
        if not anchor:return fallback
        ident,offset=anchor
        i=self._positions.get(ident)
        if i is None:
            i=self._positions.get(("session",ident[1],""));offset=0
        return fallback if i is None else self._rows[i][4]+min(max(0,offset),self._rows[i][5]-1)

    def clear(self):
        self.canvas.delete(self.tag)
        self._leave(None)
        self._live.clear();self._actions.clear();self._groups.clear()
        self._screen=None
        self._active=None
        if getattr(self.canvas,"_ccc_scene_focus",None) is self:
            self.canvas._ccc_scene_focus=None

    def close(self):
        self.clear()
        for ev,id_ in self._bindings:
            if id_:self.canvas.unbind(ev,id_)
        self._bindings.clear()
        for ev in ("<Button-1>","<Button-3>","<Enter>","<Leave>"):
            self.canvas.tag_unbind(self._control_tag,ev)
        self._fit.cache_clear()
        self._money_lines.cache_clear()

    def translated(self,dx,dy):
        """Notify after a host-level canvas.move('all', dx, dy)."""
        if self._screen is not None:
            x,y=self._screen
            self._screen=(x+dx,y+dy)

    def paint(self,top,width,height,y_origin=0,x_origin=0):
        self.measure(width)
        top,height,x0,y0=map(round,(top,height,x_origin,y_origin))
        if height<=0 or top>= (self._ends[-1] if self._ends else 0) or top+height<=0:
            self.clear();return
        x,y=x0,y0-top
        start=bisect_right(self._ends,top)
        end=bisect_right(self._ends,top+height-1)+1
        visible=self._rows[start:min(end,len(self._rows))]
        want={r[0] for r in visible}
        for key in self._live.keys()-want:
            g=self._live.pop(key)
            self.canvas.delete(g)
            for a in self._groups.pop(g,()):
                self._actions.pop(a,None)
                if self._active==a:self._focus(None)
        if self._screen is not None:
            dx,dy=x-self._screen[0],y-self._screen[1]
            if dx or dy:self.canvas.move(self.tag,dx,dy)
        self._screen=(x,y)
        for ident,kind,key,index,row_y,h in visible:
            if ident in self._live:continue
            self._serial+=1; g=self.tag+"-g"+str(self._serial)
            self._live[ident]=g;self._groups[g]=[]
            self._g,self._x,self._y=g,x,y+row_y
            if kind=="session":self._session(self.sessions[index],h)
            elif kind=="price":self._cost(self.sessions[index],h)
            elif kind=="turn":self._turn(self.sessions[index[0]],index[1],h)
            else:
                remainder=(self.remaining if kind=="more-sessions" else
                           len(self.sessions[index]["rows"])-self.limits.get(key,12))
                self._button(4,2,self._width-4,h-7,
                     ("加载更多会话" if kind=="more-sessions" else "加载更早轮次")+f"（剩余 {remainder:,}）",
                     kind,key)

    def _new_action(self,cmd,key,payload=None,copy=""):
        self._serial+=1
        tag=self.tag+"-a"+str(self._serial)
        self._actions[tag]=(cmd,key,payload,str(copy))
        self._groups[self._g].append(tag)
        return tag

    def _tags(self,action):
        return (self.tag,self._g,self._control_tag,action) if action else (self.tag,self._g)

    def _rect(self,x1,y1,x2,y2,fill,outline="",act=None):
        if x2 <= x1 or y2 <= y1:return
        return self.canvas.create_rectangle(self._x+x1,self._y+y1,self._x+x2,self._y+y2,
                              fill=fill,outline=outline,width=1 if outline else 0,tags=self._tags(act))

    def _text(self,x,y,text,role="caption",color=FG,space=None,act=None):
        text=" ".join(str(text).splitlines())
        if space is not None:text=self._fit(role,text,max(0,int(space)-3))
        if text:return self.canvas.create_text(self._x+x,self._y+y,text=text,font=self._fonts[role],
                         anchor="nw",fill=color,tags=self._tags(act))

    def _button(self,left,top,right,bottom,text,cmd,key,payload=None):
        a=self._new_action(cmd,key,payload,text)
        self._rect(left,top,right,bottom,COMMAND_BG,"#3e596f",a)
        self._text(left+8,top+max(1,(bottom-top-self._line)//2+1),text,
                   "label",BLUE,right-left-12,a)

    def _session(self,s,h):
        from .cards_ui import _stamp, _format_duration
        w=self._width;u=self._line;key=s["key"];x=15;r=max(x+1,w-x)
        self._rect(1,1,w-1,h-8,CARD,BORDER)
        self._rect(1,1,4,h-8,"#5a8ba8")
        stamp=_stamp(s.get("latest_ts")); tw=min((r-x)*.42,self._fonts["caption"].measure(stamp)+4)
        title=s.get("title") or "未命名会话"
        self._text(x,8,title,"section",FG,r-x-tw-7,self._new_action("exact",key,title,title))
        self._text(r-tw,8,stamp,"caption",TIME_INK,tw)
        ident=str(s.get("thread_id") or "")
        identity=("编号 "+ident[-8:]) if ident else "旧记录 · 未关联会话 ID"
        if self.merge_children and s.get("child_thread_ids"):
            identity+=f"  ·  已合并 {len(s['child_thread_ids'])} 个子代理会话"
        elif s.get("parent_thread_id"):
            identity+="  ·  子代理，父会话 "+str(s["parent_thread_id"])[-8:]
        self._text(x,8+u,identity,"caption",MUTED,r-x,self._new_action("exact",key,identity,ident or identity))
        self._text(x,8+2*u,f"{s.get('model_label') or '未知模型'}  ·  {number(s.get('rounds')):,} 轮  ·  {s.get('role') or 'Codex 会话'}",
                   color=LABEL,space=r-x)
        inp=number(s.get("input"));cached=min(inp,number(s.get("cached")));out=number(s.get("output"))
        scope,report,subtotal=self._price(s)
        values=(("累计 Token",compact(s.get("total")),exact(s.get("total"))),
                ("输入缓存命中",f"{cached/inp:.1%}" if inp else "—",None),
                ("累计耗时",_format_duration(s.get("duration_ms")),None),
                (scope,report[0].label,None))
        y=13+3*u;step=(r-x)/self._cols
        for j,(name,val,precise) in enumerate(values):
            xx=x+(j%self._cols)*step;yy=y+(j//self._cols)*2*u
            a=(self._new_action("price",key,(scope,report),val) if j==3 else
               self._new_action("exact",key,f"{name}  {precise}",precise) if precise else None)
            self._text(xx,yy,name,"caption",MUTED,step-5,a)
            if j==3:
                fee_lines, subtotal_lines = self._fee_lines(s,w)
                for line_idx,part in enumerate(fee_lines):
                    self._text(xx,yy+(1+line_idx)*u,part,"label",GREEN,act=a)
            else:
                self._text(xx,yy+u,val,"label",FG,step-5,a)
        y+=(8//self._cols+len(fee_lines)-1)*u
        for i,part in enumerate(subtotal_lines):
            self._text(x,y+i*u,part,color=TIME_INK)
        y+=max(1,len(subtotal_lines))*u
        self._rect(x,y,r,y+5,TRACK)
        left=x;den=inp+out
        parts=(("非缓存输入",inp-cached,ORANGE),("缓存输入",cached,BLUE),("输出",out,PURPLE))
        for j,(label,n,tint) in enumerate(parts):
            right=left+(r-x)*n/den if den else left
            if right>left:self._rect(left,y,right,y+5,tint)
            left=right
            step=(r-x)/self._legend_cols;xx=x+(j%self._legend_cols)*step;yy=y+10+(j//self._legend_cols)*2*u
            a=self._new_action("exact",key,f"{label}  {exact(n)}",exact(n))
            self._text(xx,yy,"● "+label,"caption",tint,step-5,a)
            self._text(xx,yy+u,compact(n),"label",FG,step-5,a)
        yy=h-u-20
        self._button(x,yy,min(r,x+max(120,self._fonts["label"].measure("收起轮次详情 ▴")+25)),h-13,
                     "收起轮次详情 ▴" if key in self.expanded else "展开轮次详情 ▾","toggle",key)

    def _cost(self,s,h):
        scope,report,subtotal=self._price(s); total=report[0];u=self._line;x=18;r=self._width-14
        self._rect(7,0,self._width-7,h-6,BG,BORDER)
        for i,(part,role,color) in enumerate(self._cost_lines(s,self._width)):
            if color==MUTED:
                self._text(x,5+i*u,part,role,color,r-x)
            else:
                self._text(x,5+i*u,part,role,color)
        self._button(x,h-u-15,min(r,x+max(144,self._fonts["label"].measure("查看费用明细 ›")+20)),h-9,
                     "查看费用明细 ›","price",s["key"],(scope,report))

    def _turn(self,s,j,h):
        from .cards_ui import _stamp, _format_duration
        row=s["rows"][j];key=s["key"];u=self._line;x=19;r=self._width-15
        self._rect(7,0,self._width-7,h-4,BG,BORDER)
        thread=str(row.get("thread_id") or "");tid=str(row.get("turn") or row.get("turn_id") or "")
        prefix=("子代理 "+thread[-8:]+" · ") if thread and thread!=s.get("thread_id") else ""
        if tid:prefix+=f"轮次 {tid[-8:]}  ·  "
        heading=f"{prefix}{_stamp(row.get('ts'))}  ·  {row.get('model') or '未知模型'}  ·  {usage_status_label(row)}"
        self._text(x,6,heading,"label",ORANGE if row.get("usage_status") in ("failed","aborted") else TIME_INK,
                   r-x,self._new_action("exact",key,heading,heading))
        inp=number(row.get("input"));cached=min(inp,number(row.get("cached")));output=number(row.get("output"))
        nums=(("非缓存输入",inp-cached),("缓存读取",cached),("输出",output),
              ("其中：推理",number(row.get("reasoning"))),("总 Token",row.get("total") if row.get("total") is not None else inp+output))
        fee_lines=self._turn_fee_lines(s,j,self._width)
        price_key=(key,j)
        metrics=[(name,compact(n),exact(n)) for name,n in nums]+[
             ("耗时",_format_duration(row.get("duration_ms")),None),
             ("首 Token",_format_duration(row.get("first_ms")),None),
             ("API 参考费用",self._turn_cache[price_key],None)]
        step=(r-x)/self._cols
        for i,(label,value,precise) in enumerate(metrics):
            xx=x+(i%self._cols)*step; yy=12+u+2*(i//self._cols)*u
            full=f"{label}  {precise if precise is not None else value}"
            a=self._new_action("exact",key,full,precise if precise is not None else value)
            self._text(xx,yy,label,"caption",MUTED,step-6,a)
            shown=value
            if precise and precise!=value:
                both=f"{value}（{precise}）"
                if self._fonts["label"].measure(both)<step-8:shown=both
            if i==7:
                for n,part in enumerate(fee_lines):
                    self._text(xx,yy+(n+1)*u,part,"label",GREEN,act=a)
            else:
                self._text(xx,yy+u,shown,"label",FG,step-6,a)

    def _current(self):
        return next((t for t in self.canvas.gettags("current") if t in self._actions),None)

    def _enter(self,_event):
        if self._cursor_before is None:
            self._cursor_before=self.canvas.cget("cursor")
            self.canvas.configure(cursor="hand2")

    def _leave(self,_event):
        if self._cursor_before is not None:
            self.canvas.configure(cursor=self._cursor_before)
            self._cursor_before=None

    def _focus(self,tag):
        owner=getattr(self.canvas,"_ccc_scene_focus",None)
        if tag:
            if owner is not None and owner is not self:
                owner._focus(None)
            self.canvas._ccc_scene_focus=self
        elif owner is self:
            self.canvas._ccc_scene_focus=None
        self._active=tag
        self.canvas.delete(self.tag+"-ring")
        if tag and (bbox:=self.canvas.bbox(tag)):
            x,y,r,b=bbox
            self.canvas.create_rectangle(x-1,y-1,r+1,b+1,outline=BLUE,dash=(2,2),
                         tags=(self.tag,self.tag+"-ring"),state="disabled")

    def _activate(self,tag,copy=False):
        if tag not in self._actions:return None
        cmd,key,payload,text=self._actions[tag]
        self.on_action("copy" if copy else cmd,key,text if copy else payload)
        return "break"

    def _click(self,_event):
        tag=self._current()
        if tag:
            self.canvas.focus_set()
            self._focus(tag)
        return self._activate(tag)

    def _copy(self,_event):return self._activate(self._current(),True)

    def _visible(self,tag):
        box=self.canvas.bbox(tag) if tag else None
        return bool(box and box[2]>0 and box[0]<self.canvas.winfo_width() and
                    0 <= (box[1]+box[3])/2 < self.canvas.winfo_height())

    def focus_first(self,reverse=False):
        tags=list(self._actions)
        tag=next((t for t in (reversed(tags) if reverse else tags) if self._visible(t)),None)
        if not tag:return False
        self._focus(tag)
        return True

    def _tab(self,event,step):
        if event.widget is not self.canvas or getattr(self.canvas,"_ccc_scene_focus",None) is not self:return
        items=[t for t in self._actions if self._visible(t)]
        if self._active not in items:
            self._focus(None);return
        i=items.index(self._active)+step
        if not 0<=i<len(items):
            self._focus(None);return
        self._focus(items[i]);return "break"

    def _enter_key(self,event):
        if (event.widget is self.canvas and getattr(self.canvas,"_ccc_scene_focus",None) is self
                and self._visible(self._active)):
            return self._activate(self._active)

    def _copy_key(self,event):
        if (event.widget is self.canvas and getattr(self.canvas,"_ccc_scene_focus",None) is self
                and self._visible(self._active)):
            return self._activate(self._active,True)

    def _blur(self,event):
        if event.widget is self.canvas:self._focus(None)
