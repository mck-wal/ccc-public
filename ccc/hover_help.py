"""Reusable, non-modal delayed hover help for Tk widgets."""
import tkinter as tk
from .typography import font
from .dialog_position import monitor_work_area



def beside(anchor,bounds,size,gap=10):
    """Prefer the right edge of the control, then left/below, within its monitor."""
    ax,ay,aw,ah=anchor
    l,t,r,b=bounds
    w,h=size
    clamp=lambda v,low,high:max(low,min(v,max(low,high)))
    center=ay+(ah-h)//2
    if ax+aw+gap+w<=r:
        return ax+aw+gap,clamp(center,t,b-h)
    if ax-gap-w>=l:
        return ax-gap-w,clamp(center,t,b-h)
    x=clamp(ax,l,r-w)
    y=ay+ah+gap if ay+ah+gap+h<=b else ay-gap-h
    return x,clamp(y,t,b-h)


def visible_client(origin, size, work, margin=6):
    """Return the visible intersection in *client* coordinates, not monitor pixels."""
    rx, ry = origin
    w, h = size
    l, t, r, b = work
    l, t, r, b = max(0,l-rx), max(0,t-ry), min(w,r-rx), min(h,b-ry)
    if r <= l or b <= t:
        return None
    mx, my = min(margin,(r-l-1)//2), min(margin,(b-t-1)//2)
    return l+mx,t+my,r-mx,b-my


def help_badge(owner,title,text,*,background="#181c20",delay_ms=480):
    """A quiet question mark. Click never opens a modal; keyboard can show the same hint."""
    badge=tk.Button(owner,text="?",bg=background,fg="#93befb",activebackground="#283847",
                    activeforeground="#eef6ff",height=1,width=2,bd=0,padx=1,pady=0,cursor="hand2",
                    anchor="center",default="disabled",
                    highlightthickness=1,highlightbackground=background,highlightcolor="#78adff",
                    font=font("label"),relief="flat",takefocus=True)
    help_ui=HoverHelp(badge,text,delay_ms=delay_ms,title=title)
    badge.ccc_help=help_ui
    badge.bind("<FocusIn>",help_ui._on_enter,add="+")
    badge.bind("<FocusOut>",lambda e:help_ui.dismiss(),add="+")
    def from_keyboard(_e=None):
        help_ui._cancel_show()
        help_ui._show()
        return "break"
    for key in ("<F1>","<Return>","<KeyPress-space>"):
        badge.bind(key,from_keyboard,add="+")
    return badge


class _InlineHint(tk.Frame):
    def state(self):
        return "normal" if self.winfo_manager()=="place" else "withdrawn"


class HoverHelp:
    """Show dark help after hovering a widget (and optionally its descendants).

    ``text`` may be a string or a zero-argument resolver, so translation/help
    dictionaries can be loaded lazily. ``close`` removes all owned bindings and
    cancels pending callbacks. ``dismiss`` hides the popup but keeps bindings.
    """
    GLOBAL_EVENTS = ("<ButtonPress>", "<MouseWheel>", "<Button-4>", "<Button-5>", "<Escape>")

    def __init__(self, widget, text, delay_ms=550, *, include_children=False, root=None, title="", canvas_tag=None):
        self.widget = widget
        self.canvas_tag = canvas_tag
        self._item_bindings = []
        self.root = root or widget.winfo_toplevel()
        self.text = text
        self.delay_ms = max(0, int(delay_ms))
        self.include_children = include_children
        self._timer = None
        self._leave_timer = None
        self._bindings = []
        self._global_bindings = []
        self._closed = False
        # A child overlay is not a second HWND and cannot deactivate its owner.
        self._popup = _InlineHint(self.root,bg="#52718d",padx=1,pady=1,takefocus=False)
        card=tk.Frame(self._popup,bg="#1e2b37",padx=12,pady=9)
        card.pack(fill="both",expand=True)
        self._popup_title = None
        if title:
            self._popup_title = tk.Label(card,text=title,bg="#1e2b37",fg="#b4d5ff",
                     font=font("label"),anchor="w",justify="left",padx=0,pady=0,bd=0)
            self._popup_title.pack(fill="x",pady=(0,4))
        self._popup_label = tk.Label(card, bg="#1e2b37", fg="#edf2f4",
                                     font=font("caption"), justify="left",
                                     anchor="w", padx=0, pady=0, wraplength=340,
                                     takefocus=False, borderwidth=0)
        self._popup_label.pack()
        self._popup.bind("<Enter>", lambda _e:self._cancel_leave(), add="+")
        self._popup.bind("<Leave>", self._on_leave, add="+")
        targets = self._descendants(widget) if include_children else [widget]
        self._targets = tuple(targets)
        for target in self._targets:
            for sequence, callback in (("<Enter>", self._on_enter), ("<Leave>", self._on_leave),
                                       ("<Destroy>", self._on_target_destroy),("<Unmap>", self._on_target_unmap)):
                if canvas_tag and sequence in ("<Enter>", "<Leave>"):
                    funcid = widget.tag_bind(canvas_tag, sequence, callback, add="+")
                    self._item_bindings.append((sequence, funcid))
                    continue
                funcid = target.bind(sequence, callback, add="+")
                if funcid:
                    self._bindings.append((target, sequence, funcid))
        # Only the hovered/pending help needs dismiss events. Registering every
        # tooltip on root Configure used to turn one child layout into N Python
        # callbacks and N Tcl event conversions, including on inactive pages.
        self._root_bindings = []
        self._showing = False

    def _watch_interactions(self):
        if self._global_bindings or self._closed:
            return
        for sequence in self.GLOBAL_EVENTS:
            funcid = self.root.bind_all(sequence, self._on_global_event, add="+")
            if funcid:
                self._global_bindings.append((sequence, funcid))
        for sequence in ("<FocusOut>", "<Unmap>", "<Configure>"):
            funcid = self.root.bind(sequence, self._on_root_event, add="+")
            if funcid:
                self._root_bindings.append((sequence, funcid))

    def _unwatch_interactions(self):
        for sequence, funcid in self._root_bindings:
            try:
                self.root.unbind(sequence, funcid)
            except tk.TclError:
                pass
        self._root_bindings.clear()
        for sequence, funcid in self._global_bindings:
            try:
                self.root._unbind(("bind", "all", sequence), funcid)
            except tk.TclError:
                pass
        self._global_bindings.clear()

    @staticmethod
    def _descendants(widget):
        found = [widget]
        try:
            for child in widget.winfo_children():
                found.extend(HoverHelp._descendants(child))
        except tk.TclError:
            pass
        return found

    def _on_enter(self, _event=None):
        if self._closed:
            return
        self._cancel_leave()
        self._cancel_show()
        self._watch_interactions()
        self._timer = self.root.after(self.delay_ms, self._show)

    def _on_leave(self, _event=None):
        self._cancel_show()
        self._cancel_leave()
        if self._closed:
            return
        if self.include_children:
            self._leave_timer = self.root.after(45,self._check_pointer)
        else:
            self.dismiss()

    def _check_pointer(self):
        self._leave_timer = None
        if self._closed:
            return
        try:
            target = self.root.winfo_containing(self.root.winfo_pointerx(), self.root.winfo_pointery())
            if target is not None and (self._is_descendant(target, self.widget) or
                                       self._is_descendant(target, self._popup)):
                return
        except tk.TclError:
            pass
        self.dismiss()

    @staticmethod
    def _is_descendant(widget, ancestor):
        while widget is not None:
            if widget is ancestor:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _show(self):
        self._timer = None
        if self._closed:
            return
        try:
            content = self.text() if callable(self.text) else self.text
            content = str(content or "").strip()
            if not content or not self.widget.winfo_exists():
                self.dismiss()
                return
            self._watch_interactions()
            scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
            width,height=self.root.winfo_width(),self.root.winfo_height()
            # Used only when the owner is still in its first layout cycle.
            if width<=1: width=self.root.winfo_reqwidth()
            if height<=1: height=self.root.winfo_reqheight()
            rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
            anchor=(self.widget.winfo_rootx()-rx,
                    self.widget.winfo_rooty()-ry,
                    self.widget.winfo_width(),self.widget.winfo_height())
            if self.canvas_tag:
                box = self.widget.bbox(self.canvas_tag)
                if not box or not self.widget.winfo_ismapped():
                    self.dismiss()
                    return
                x0, y0 = self.widget.canvasx(0), self.widget.canvasy(0)
                if box[2] <= x0 or box[3] <= y0 or box[0] >= x0+anchor[2] or box[1] >= y0+anchor[3]:
                    self.dismiss()
                    return
                anchor = (round(anchor[0]+box[0]-x0), round(anchor[1]+box[1]-y0),
                          box[2]-box[0], box[3]-box[1])
            work = monitor_work_area(self.root, point=(round(rx+anchor[0]+anchor[2]/2),
                                                      round(ry+anchor[1]+anchor[3]/2)))
            bounds = visible_client((rx,ry),(width,height),work)
            if not bounds:
                self.dismiss()
                return
            max_wrap = max(1,bounds[2]-bounds[0]-30)
            wrap = min(int(340*scale), max_wrap)
            self._popup_label.configure(text=content,wraplength=wrap)
            if self._popup_title is not None:
                self._popup_title.configure(wraplength=wrap)
            self._popup.update_idletasks()
            if self._popup.winfo_reqheight()>bounds[3]-bounds[1] and wrap<max_wrap:
                # Short windows can show a wide, shallower card instead.
                self._popup_label.configure(wraplength=max_wrap)
                if self._popup_title is not None:
                    self._popup_title.configure(wraplength=max_wrap)
                self._popup.update_idletasks()
            size=(self._popup.winfo_reqwidth(),self._popup.winfo_reqheight())
            x,y=beside(anchor,bounds,size,max(8,int(10*scale)))
            self._popup.place(x=x,y=y)
            self._popup.lift()
            self._showing = True
        except (tk.TclError, AttributeError, TypeError, ValueError):
            self.dismiss()

    def _on_global_event(self, _event=None):
        self.dismiss()

    def _on_root_event(self, event):
        if event.type == tk.EventType.Destroy and event.widget is self.root:
            self.close()
        elif event.type in (tk.EventType.Unmap,tk.EventType.Configure) and event.widget is self.root:
            self.dismiss()
        elif event.type == tk.EventType.FocusOut:
            try:
                self.root.after_idle(self._check_focus)
            except tk.TclError:
                self.dismiss()

    def _check_focus(self):
        if self._closed:
            return
        try:
            if self.root.focus_displayof() is None:
                self.dismiss()
        except tk.TclError:
            self.dismiss()

    def _on_target_unmap(self,event):
        if event.widget is self.widget:
            self.dismiss()

    def _on_target_destroy(self, event):
        if event.widget is self.widget:
            self.close()

    def _cancel_show(self):
        if self._timer is not None:
            try:
                self.root.after_cancel(self._timer)
            except tk.TclError:
                pass
            self._timer = None

    def _cancel_leave(self):
        if self._leave_timer is not None:
            try:
                self.root.after_cancel(self._leave_timer)
            except tk.TclError:
                pass
            self._leave_timer = None

    def dismiss(self):
        self._cancel_show()
        self._cancel_leave()
        self._unwatch_interactions()
        if self._showing and not self._closed:
            self._showing = False
            try:
                self._popup.place_forget()
            except tk.TclError:
                pass

    def close(self):
        if self._closed:
            return
        self._closed = True
        if getattr(self.widget,"ccc_help",None) is self:
            del self.widget.ccc_help
        self._cancel_show()
        self._cancel_leave()
        for sequence, funcid in self._item_bindings:
            try:
                self.widget.tag_unbind(self.canvas_tag, sequence, funcid)
            except tk.TclError:
                pass
        self._item_bindings.clear()
        for widget, sequence, funcid in self._bindings:
            try:
                widget.unbind(sequence, funcid)
            except tk.TclError:
                pass
        self._bindings.clear()
        self._unwatch_interactions()
        try:
            self._popup.destroy()
        except tk.TclError:
            pass
