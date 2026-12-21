"""Semantic text roles for the dark CCC UI, using DPI-aware Tk point sizes.

Keep labels and values distinct through weight and ink, not through tiny type.
Use spacing, rather than shrinking essential numbers, to keep tables dense.
"""
FONT = "Microsoft YaHei UI"
PRIMARY_INK = "#f1f5fa"
LABEL_INK = "#d7e3ef"
SECONDARY_INK = "#b8c7d5"
TIME_INK = "#bdd8ef"

_ROLES = {
    "caption": (10, "normal"),
    "axis": (10, "normal"),
    "label": (10, "bold"),
    "table": (10, "normal"),
    "body": (11, "normal"),
    "section": (12, "bold"),
    "value": (17, "bold"),
    "title": (18, "bold"),
}


def font(role):
    """A Tk font spec, not a per-widget Tcl font allocation."""
    size, weight = _ROLES[role]
    return (FONT, size, weight)
