"""Position CCC-created windows on their owner's monitor before first show."""

def monitor_work_area(parent):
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
        monitor = monitor_from_window(parent.winfo_id(), 2)  # nearest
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


def show_centered(dialog, parent, size=None):
    """Map an initially withdrawn Toplevel centered over its CCC owner."""
    parent.update_idletasks()
    work = monitor_work_area(parent)
    mapped = parent.winfo_viewable()
    if mapped:
        owner = (parent.winfo_rootx(), parent.winfo_rooty(),
                 parent.winfo_width(), parent.winfo_height())
    else:
        left, top, right, bottom = work
        owner = (left, top, right-left, bottom-top)
    width, height = size or (dialog.winfo_reqwidth(), dialog.winfo_reqheight())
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
