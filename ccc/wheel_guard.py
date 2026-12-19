"""Keep wheel gestures from silently selecting a different form value."""
from __future__ import annotations

import tkinter as tk

_WHEEL_SEQUENCES = (
    "<MouseWheel>", "<Shift-MouseWheel>", "<Alt-MouseWheel>",
    "<Shift-Alt-MouseWheel>", "<Button-4>", "<Button-5>",
)
_SELECTOR_CLASSES = ("TCombobox", "TSpinbox", "Spinbox")


def _ancestors(widget):
    while widget is not None:
        yield widget
        widget = getattr(widget, "master", None)


def _scroll_view(view, event):
    number = getattr(event, "num", None)
    if number in (4, 5):
        units = -3 if number == 4 else 3
    else:
        delta = int(getattr(event, "delta", 0) or 0)
        if not delta:
            return
        accumulated = delta + getattr(view, "_ccc_wheel_remainder", 0)
        notches = int(accumulated / 120)
        view._ccc_wheel_remainder = accumulated - notches * 120
        units = -notches * 3
    if units:
        viewport=getattr(view,"_ccc_frame_viewport",None)
        if viewport is not None:
            viewport.scroll_units(units)
        else:
            view.yview_scroll(units, "units")


def register_scroll_area(container, target, *, enabled=None):
    """Route selector wheels to a sibling scrollable view or an event callback."""
    def route(event):
        if enabled is not None and not enabled():
            return
        if hasattr(target, "yview_scroll"):
            _scroll_view(target, event)
        else:
            target(event)
    container._ccc_selector_wheel_route = route


def _guard(event):
    # Only the selector itself gets this binding. An open combobox's popup
    # is a separate Listbox in Tk and keeps all of its native input bindings.
    for ancestor in _ancestors(event.widget):
        route = getattr(ancestor, "_ccc_selector_wheel_route", None)
        if route is not None:
            route(event)
            break
        if isinstance(ancestor, tk.Canvas) and ancestor.cget("yscrollcommand"):
            _scroll_view(ancestor, event)
            break
    # Also suppress fractional movement and unscrollable pages. A wheel
    # must never write a value; mouse clicks and keyboard selection still work.
    return "break"


def install(root):
    """Install once for the Tk interpreter, including future modal controls."""
    if getattr(root, "_ccc_selector_wheel_installed", False):
        return
    for class_name in _SELECTOR_CLASSES:
        for sequence in _WHEEL_SEQUENCES:
            root.bind_class(class_name, sequence, _guard)
    root._ccc_selector_wheel_installed = True
