"""Confined, adaptive vertical scrolling for a frame embedded in a Tk Canvas."""
import tkinter as tk
from tkinter import ttk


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
        self.canvas._ccc_frame_viewport=self
        parent=canvas.master
        parent.grid_columnconfigure(col,minsize=bar.winfo_reqwidth())
        bar.grid(row=row,column=col,sticky="ns")
        bar.grid_remove()
        canvas.configure(yscrollcommand=bar.set,confine=True,yscrollincrement=0)
        canvas.bind("<Configure>",self._resized,add="+")
        body.bind("<Configure>",self._reflow,add="+")
        scope=canvas.winfo_toplevel()
        bindings=[(seq,scope.bind(seq,self._descendant_changed,add="+")) for seq in ("<Map>","<Unmap>")]
        def destroy(event):
            if event.widget is not canvas:
                return
            if self._pending is not None:
                try:
                    canvas.after_cancel(self._pending)
                except tk.TclError:
                    pass
                self._pending=None
            for sequence,callback in bindings:
                try:
                    scope.unbind(sequence,callback)
                except tk.TclError:
                    pass
        canvas.bind("<Destroy>",destroy,add="+")
        self.refresh()

    def _descendant_changed(self,event):
        widget=event.widget
        while isinstance(widget,tk.Misc):
            if widget is self.body:
                self._reflow()
                break
            widget=getattr(widget,"master",None)

    def _reflow(self,_event=None):
        if self._pending is None and self.canvas.winfo_exists():
            self._pending=self.canvas.after_idle(self._settled)

    def _settled(self):
        self._pending=None
        self.refresh()

    def _resized(self,event):
        self.canvas.itemconfigure(self.item,width=max(1,event.width))
        self.refresh()

    @property
    def can_scroll(self):
        return self.height > self.canvas.winfo_height()

    def refresh(self,_event=None,*,top=False):
        canvas=self.canvas
        if not canvas.winfo_exists():
            return
        w=max(1,canvas.winfo_width())
        viewport=max(1,canvas.winfo_height())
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

    def scroll_units(self,units):
        self.refresh()
        if not self.visible:
            return
        last=max(0,self.height-self.canvas.winfo_height())
        target=min(last,max(0,self.canvas.canvasy(0)+units*16))
        self.canvas.yview_moveto(target/self.height)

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
