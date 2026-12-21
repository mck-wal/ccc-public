"""Confined, adaptive vertical scrolling for a frame embedded in a Tk Canvas."""
import tkinter as tk
from tkinter import ttk


class _BandBackedFrame(tk.Frame):
    """An ordinary geometry parent with a solid, bounded-size paint surface.

    Tk 9.0.0-.4 tkFrame.c: DisplayFrame returns before allocating a pixmap
    when -background is empty. A set of opaque 384px background bands fills
    all gaps (including padding), avoiding any dependency on transparency or
    the Windows compositor. Placed bands do not contribute to requested size.
    """
    _band_height=384

    def __init__(self, master, color, **options):
        super().__init__(master, background="", **options)
        self._band_color=color
        self._bands=[]
        self.bind("<Configure>",self._tile,add="+")

    def winfo_children(self):
        # Rendering the session list clears its data widgets. Decoration belongs
        # to the host and must not change counts, be recycled, or be destroyed.
        return [w for w in super().winfo_children() if not getattr(w,"_ccc_bg_band",False)]

    def _tile(self,event):
        count=(max(1,event.height)+self._band_height-1)//self._band_height
        while len(self._bands)<count:
            i=len(self._bands)
            tile=tk.Frame(self,background=self._band_color,borderwidth=0,
                          highlightthickness=0,takefocus=0)
            tile._ccc_bg_band=True
            tile.place(x=0,y=i*self._band_height,relwidth=1,height=self._band_height)
            tile.lower()
            self._bands.append(tile)
        while len(self._bands)>count:
            self._bands.pop().destroy()


def dashboard_body(master, color, **options):
    # The 9.0.5 upstream fix restores viewport-efficient drawing for ordinary
    # frames. Avoid complicating those runtimes, Tk 8.6, or non-Windows ports.
    interp=master.tk
    version=interp.call("package","present","Tk")
    if (interp.call("tk","windowingsystem")=="win32"
            and int(interp.call("package","vcompare",version,"9.0.0"))>=0
            and int(interp.call("package","vcompare",version,"9.0.5"))<0):
        return _BandBackedFrame(master,color,**options)
    return tk.Frame(master,bg=color,**options)


def _listen_for_structure(canvas):
    """One dispatcher per toplevel. An off-screen canvas item can shrink without
    receiving Configure: child Map/Unmap still notifies its owning viewport."""
    root = canvas.winfo_toplevel()
    if getattr(root, "_ccc_viewport_listener", False):
        return
    def changed(event):
        obj = event.widget
        while isinstance(obj, tk.Misc):
            port = getattr(obj, "_ccc_viewport_body", None)
            if port is not None:
                port._reflow()
            obj = obj.master
    for sequence in ("<Map>", "<Unmap>"):
        root.bind(sequence, changed, add="+")
    root._ccc_viewport_listener = True


class FrameViewport:
    """Keep a canvas at y=0 when the body fits and clamp to real content otherwise."""

    def __init__(self, canvas, body, bar, *, col=1, row=0):
        self.canvas, self.body, self.bar = canvas, body, bar
        self.item=canvas.create_window(0,0,window=body,anchor="nw")
        self.col, self.row=col,row
        self.height=1
        self._region=None
        self._pending=None
        self.visible=False
        self._scroll_pending=None
        self._target=None
        self._subpixel=0.0
        self._viewport_height=1
        self._visible_width=0
        self.canvas._ccc_frame_viewport=self
        parent=canvas.master
        parent.grid_columnconfigure(col,minsize=bar.winfo_reqwidth())
        bar.grid(row=row,column=col,sticky="ns")
        bar.grid_remove()
        canvas.configure(yscrollcommand=bar.set,confine=True,yscrollincrement=0)
        # A thumb drag emits a stream of absolute positions. Present only its
        # newest pending position; otherwise moving the long native child frame
        # repaints obsolete intermediate positions before reaching the mouse.
        bar.configure(command=self._scrollbar_command)
        canvas.bind("<Configure>",self._resized,add="+")
        body.bind("<Configure>",self._reflow,add="+")
        body._ccc_viewport_body=self
        _listen_for_structure(canvas)
        def destroy(event):
            if event.widget is not canvas:
                return
            for timer in (self._pending,self._scroll_pending):
                if timer is not None:
                    try:
                        canvas.after_cancel(timer)
                    except tk.TclError:
                        pass
            self._pending=self._scroll_pending=None
            self._target=None
        canvas.bind("<Destroy>",destroy,add="+")
        canvas.bind("<Unmap>",self._cancel_scroll,add="+")
        self.refresh()

    def _cancel_scroll(self,_event=None):
        if self._scroll_pending is not None:
            self.canvas.after_cancel(self._scroll_pending)
            self._scroll_pending=None
        self._target=None
        self._subpixel=0.0

    def _reflow(self,_event=None):
        if self._pending is None and self.canvas.winfo_exists():
            self._pending=self.canvas.after_idle(self._settled)

    def _settled(self):
        self._pending=None
        self.refresh()

    def _resized(self,event):
        width=max(1,event.width)
        if width != self._visible_width:
            self.canvas.itemconfigure(self.item,width=width)
            self._visible_width=width
        self._reflow()

    @property
    def can_scroll(self):
        return self.height > self.canvas.winfo_height()

    def refresh(self,_event=None,*,top=False):
        canvas=self.canvas
        if not canvas.winfo_exists():
            return
        w=max(1,canvas.winfo_width())
        if top:
            self._cancel_scroll()
        viewport=self._viewport_height=max(1,canvas.winfo_height())
        body_height=max(1,self.body.winfo_reqheight())
        before=max(0,canvas.canvasy(0))
        self.height=max(body_height,viewport)
        region=(0,0,w,self.height)
        if self._region!=region:
            canvas.configure(scrollregion=region)
            self._region=region
        overflow=body_height>viewport and viewport>1
        if overflow!=self.visible:
            self.visible=overflow
            if overflow:
                self.bar.grid(row=self.row,column=self.col,sticky="ns")
            else:
                self.bar.grid_remove()
        end=max(0,self.height-viewport)
        target=0 if top or not overflow else min(end,before)
        if abs(canvas.canvasy(0)-target)>.5:
            canvas.yview_moveto(target/self.height)

    def scroll_wheel(self, event):
        number=getattr(event,"num",None)
        if number in (4,5):
            self.scroll_units(-3 if number==4 else 3)
        else:
            delta=getattr(event,"delta",0) or 0
            self.scroll_units(-delta / 40)

    def scroll_units(self,units):
        if not self.visible or not units:
            return
        if self._target is None:
            self._target=self.canvas.canvasy(0)+self._subpixel
        # Clamp each intent so a rapid reversal at either edge feels immediate.
        limit=max(0,self.height-self._viewport_height)
        self._queue_position(min(limit,max(0,self._target+units*16)))

    def _queue_position(self, pixel):
        self._target=pixel
        if self._scroll_pending is None:
            self._scroll_pending=self.canvas.after_idle(self._flush_scroll)

    def _scrollbar_command(self, action, *args):
        if action == "moveto" and self.visible:
            limit=max(0,self.height-self._viewport_height)
            # Absolute drag supersedes a queued wheel movement. A wheel event
            # arriving next starts from *this* target, not the last old frame.
            self._subpixel=0.0
            self._queue_position(min(limit,max(0,float(args[0])*self.height)))
            return
        # Native arrows, page and keyboard actions keep Tk's original units.
        # Apply a preceding drag before moving relative to it.
        if self._scroll_pending is not None:
            self.canvas.after_cancel(self._scroll_pending)
            self._flush_scroll()
        self._subpixel=0.0
        self.canvas.yview(action,*args)

    def _flush_scroll(self):
        self._scroll_pending=None
        desired,self._target=self._target,None
        if not self.visible or desired is None:
            return
        limit=max(0,self.height-self._viewport_height)
        target=min(limit,max(0,desired))
        before=self.canvas.canvasy(0)
        pixel=round(target)
        if before!=pixel:
            self.canvas.yview_moveto(pixel/self.height)
        self._subpixel=target-pixel

    def bind_wheel(self,scope):
        """Do not send nested Text/Listbox/Treeview wheel events to the outer form."""
        from .wheel_guard import _scroll_view
        def wheel(event):
            widget=event.widget
            while widget is not None and widget is not self.canvas:
                if isinstance(widget,(tk.Text,tk.Listbox,ttk.Treeview)):
                    return None
                widget=getattr(widget,"master",None)
            if widget is self.canvas:
                _scroll_view(self.canvas,event)
                return "break"
            return None
        for sequence in ("<MouseWheel>","<Button-4>","<Button-5>"):
            scope.bind(sequence,wheel,add="+")
