"""One native paint surface for the scrolling usage report. No window items.

Toolbars, text inputs and native dialogs live *outside* the viewport. Scroll
targets are pixel positions; retained graphics are translated in one Tk call.
"""
import tkinter as tk


class UsageCanvas(tk.Canvas):
    def canvasy(self,screeny,gridspacing=None):
        value=float(screeny)+getattr(getattr(self,"_ccc_frame_viewport",None),"offset",0)
        return value if not gridspacing else round(value/gridspacing)*gridspacing

    def yview(self,*args):
        port=getattr(self,"_ccc_frame_viewport",None)
        if not port:return (0.,1.)
        if args:
            port.command(*args)
        else:
            return port.fractions()

    def yview_moveto(self,fraction):
        self.yview("moveto",fraction)

    def yview_scroll(self,n,what):
        self.yview("scroll",n,what)


class UsageViewport:
    """Fixed-size display-list compositor with bounded overscan."""
    def __init__(self,canvas,bar,overview,sessions):
        self.canvas,self.bar,self.overview,self.sessions=canvas,bar,overview,sessions
        self.height=self._viewport_height=self.width=1
        self.offset=0
        self._target=None
        self._scroll_pending=self._rebuild=None
        self._residual=0.
        self._buffer=None
        self.split=0
        self.visible=False
        self._last_drawn=0
        canvas._ccc_frame_viewport=self
        bar.configure(command=self.command)
        canvas.bind("<Configure>",lambda _e:self.invalidate(),add="+")
        canvas.bind("<Destroy>",self._destroy,add="+")
        canvas.bind("<FocusIn>",self._focus_first,add="+")
        canvas.bind("<Unmap>",lambda _e:self._cancel_motion(),add="+")
        for key,where in (("Prior",-1),("Next",1),("Home","first"),("End","last"),("Up",-.09),("Down",.09)):
            canvas.bind("<"+key+">",lambda e,x=where:self._key(x),add="+")

    def _focus_first(self,event):
        if event.widget is not self.canvas or getattr(self.canvas,"_ccc_scene_focus",None):return
        scenes=(self.overview,self.sessions) if self.offset<self.split else (self.sessions,self.overview)
        for scene in scenes:
            if hasattr(scene,"focus_first") and scene.focus_first():
                break

    @property
    def can_scroll(self):return self.height>self._viewport_height

    def _key(self,where):
        self._queue(0 if where=="first" else self.height if where=="last"
                    else self.offset+where*.93*self._viewport_height)
        return "break"

    def fractions(self):
        h=max(1,self.height)
        return self.offset/h,min(1.,(self.offset+self._viewport_height)/h)

    def _destroy(self,event):
        if event.widget is self.canvas:
            self._cancel_motion()
            if self._rebuild:
                self.canvas.after_cancel(self._rebuild)
                self._rebuild=None

    def _cancel_motion(self):
        if self._scroll_pending:
            self.canvas.after_cancel(self._scroll_pending)
            self._scroll_pending=None
        self._target=None
        self._residual=0.

    def invalidate(self):
        if self._rebuild is None and self.canvas.winfo_exists():
            self._rebuild=self.canvas.after_idle(self._refresh_idle)

    def _refresh_idle(self):
        self._rebuild=None
        self.refresh()

    def capture_anchor(self):
        return self.offset, (self.sessions.anchor(self.offset-self.split)
                             if self.offset>=self.split else None)

    def refresh(self,_event=None,*,top=False,anchor=None):
        if not self.canvas.winfo_exists():return
        if self._rebuild:
            self.canvas.after_cancel(self._rebuild)
            self._rebuild=None
        if top:
            self._cancel_motion()
        self.width=max(1,self.canvas.winfo_width())
        self._viewport_height=max(1,self.canvas.winfo_height())
        self.split=self.overview.measure(self.width)
        self.height=max(self._viewport_height,self.split+self.sessions.measure(self.width))
        if anchor is not None:
            pixel,key=anchor
            position=pixel if key is None else self.split+self.sessions.restore(key,pixel-self.split)
        else:
            position=0 if top else self.offset
        self.visible=self.can_scroll
        self._buffer=None
        self._apply(position,force=True)

    def command(self,action,*args):
        if action=="moveto":
            self._residual=0.
            self._queue(float(args[0])*self.height)
        elif action=="scroll":
            current=self.offset if self._target is None else self._target
            stride=.90*self._viewport_height if args[1]=="pages" else max(16,self._viewport_height*.08)
            self._queue(current+int(args[0])*stride)

    _scrollbar_command=command

    def scroll_units(self,units):
        if units and self.visible:
            target=self.offset+self._residual if self._target is None else self._target
            self._queue(target+units*16)

    def scroll_wheel(self,event):
        n=getattr(event,"num",None)
        self.scroll_units(-3 if n==4 else 3 if n==5 else -(getattr(event,"delta",0) or 0)/40)

    def _queue(self,value):
        self._target=max(0,min(value,self.height-self._viewport_height))
        if self._scroll_pending is None:
            # First action at the next event-loop opportunity; burst positions
            # collapse to their final target rather than replaying a backlog.
            self._scroll_pending=self.canvas.after(0,self._flush)

    def _flush(self):
        self._scroll_pending=None
        value,self._target=self._target,None
        if value is not None:
            self._residual=value-round(value)
            self._apply(round(value))

    def _apply(self,target,force=False):
        self.offset=int(max(0,min(round(target),self.height-self._viewport_height)))
        self.bar.set(*self.fractions())
        lo=self.offset
        hi=lo+self._viewport_height
        dy=self._last_drawn-lo
        if self._buffer and self._buffer[0]<=lo and self._buffer[1]>=hi and not force:
            if dy:
                self.canvas.move("all",0,dy)
                if hasattr(self.sessions,"translated"):
                    self.sessions.translated(0,dy)
                if hasattr(self.overview,"translated"):
                    self.overview.translated(0,dy)
            self._last_drawn=lo
            return
        extra=max(192,self._viewport_height//2)
        a,b=max(0,lo-extra),min(self.height,hi+extra)
        self._buffer=a,b
        # Both calls are in one event callback. No forcing update()/repaint
        # between the old and new content; Tk presents one composed Canvas.
        if a<self.split:
            self.overview.paint(a,self.width,min(self.split,b)-a,a-lo)
        else:
            self.overview.clear()
        if b>self.split:
            start=max(a,self.split)
            self.sessions.paint(start-self.split,self.width,b-start,start-lo)
        else:
            self.sessions.clear()
        self._last_drawn=lo
