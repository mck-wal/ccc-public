"""Position CCC-created windows on their owner's monitor before first show."""

def monitor_work_area(parent, *, point=None):
    """Get the real monitor work area, excluding the Windows taskbar."""
    if parent.tk.call("tk", "windowingsystem") == "win32":
        from ctypes import WinDLL, Structure, POINTER, byref, sizeof, wintypes

        class MonitorInfo(Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32 = WinDLL("user32", use_last_error=True)
        monitor_from_window = user32.MonitorFromWindow
        monitor_from_window.argtypes = (wintypes.HWND, wintypes.DWORD)
        monitor_from_window.restype = wintypes.HANDLE
        get_monitor_info = user32.GetMonitorInfoW
        get_monitor_info.argtypes = (wintypes.HANDLE, POINTER(MonitorInfo))
        get_monitor_info.restype = wintypes.BOOL
        if point is None:
            monitor = monitor_from_window(parent.winfo_id(), 2)  # nearest
        else:
            monitor_from_point = user32.MonitorFromPoint
            monitor_from_point.argtypes = (wintypes.POINT, wintypes.DWORD)
            monitor_from_point.restype = wintypes.HANDLE
            monitor = monitor_from_point(wintypes.POINT(*point), 2)
        info = MonitorInfo()
        info.size = sizeof(info)
        if monitor and get_monitor_info(monitor, byref(info)):
            rect = info.work
            return rect.left, rect.top, rect.right, rect.bottom

    return 0, 0, parent.winfo_screenwidth(), parent.winfo_screenheight()


def _position(owner, work, width, height, inset_x=0, inset_y=0):
    """Center the client area; keep the surrounding window inside the work area."""
    left, top, right, bottom = work
    px, py, pw, ph = owner
    # Leave room for the title bar and resize borders even on a small monitor.
    border = max(8, inset_x)
    max_width = max(1, right-left-inset_x-border)
    max_height = max(1, bottom-top-inset_y-border)
    width, height = min(width, max_width), min(height, max_height)
    x = px+(pw-width)//2-inset_x
    y = py+(ph-height)//2-inset_y
    return (width, height,
            max(left, min(x, right-width-inset_x-border)),
            max(top, min(y, bottom-height-inset_y-border)))


def show_centered(dialog, parent, size=None, *, scroll=None):
    """Fit laid-out content before showing; preferences are floors, not fixed sizes."""
    parent.update_idletasks()
    dialog.update_idletasks()
    work = monitor_work_area(parent)
    mapped = parent.winfo_viewable()
    if mapped:
        owner = (parent.winfo_rootx(), parent.winfo_rooty(),
                 parent.winfo_width(), parent.winfo_height())
    else:
        left, top, right, bottom = work
        owner = (left, top, right-left, bottom-top)
    preferred_width, preferred_height = size or (0, 0)
    req_width, req_height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    if scroll is not None:
        body, viewport = scroll
        # A Canvas does not propagate its embedded widget's natural height.
        # Add only the non-scrolling chrome (footer/header and outer padding).
        req_height = max(req_height, body.winfo_reqheight() + max(0, req_height-viewport.winfo_reqheight()))
    width, height = max(preferred_width, req_width), max(preferred_height, req_height)
    # Use the mapped owner's standard decorations. On Windows a withdrawn
    # dialog can report an arbitrary provisional top-left until it is mapped.
    ix = max(0, parent.winfo_rootx()-parent.winfo_x()) if mapped else 0
    iy = max(0, parent.winfo_rooty()-parent.winfo_y()) if mapped else 0
    width, height, x, y = _position(owner, work, width, height, ix, iy)
    mw, mh = dialog.minsize()
    if width < mw or height < mh:
        dialog.minsize(min(width, mw), min(height, mh))
    # A literal '+' before a negative coordinate keeps it absolute in Tk.
    dialog.geometry(f"{width}x{height}+{x}+{y}")
    dialog.deiconify()


def wrap_to(widget, available, *, padding=24, floor=100):
    """Reflow labels with their container on narrow/high-DPI dialogs."""
    def reflow(event):
        width=max(floor,event.width-padding)
        if int(widget.cget("wraplength"))!=width:
            widget.configure(wraplength=width)
    available.bind("<Configure>",reflow,add="+")


def scroll_form(dialog, *, padding=14, background=None):
    """A dialog body which scrolls only inside this dialog, with independent footer."""
    import tkinter as tk
    from tkinter import ttk
    from .wheel_guard import register_scroll_area
    from .scroll_viewport import FrameViewport
    outer=ttk.Frame(dialog)
    canvas=tk.Canvas(outer,highlightthickness=0,bd=0,width=450,height=260)
    if background:
        canvas.configure(background=background)
    bar=ttk.Scrollbar(outer,orient="vertical",command=canvas.yview)
    outer.rowconfigure(0,weight=1)
    outer.columnconfigure(0,weight=1)
    canvas.grid(row=0,column=0,sticky="nsew")
    body=ttk.Frame(canvas,padding=padding)
    view=FrameViewport(canvas,body,bar)
    register_scroll_area(body,canvas)
    view.bind_wheel(dialog)
    return outer,body,canvas
