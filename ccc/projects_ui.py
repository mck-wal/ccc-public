"""Project group overview for the existing ttk parent page."""
from tkinter import ttk
from .ui_style import aux_table_tag, install_aux_table_colors


def build(parent, store, select_folder):
    """Build the overview and return a callable that refreshes its rows."""
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="双击分组或按 Enter 查看该分组的任务。").pack(
        anchor="w", padx=6, pady=(4, 3)
    )
    body = ttk.Frame(frame)
    body.pack(fill="both", expand=True, padx=6, pady=(0, 4))
    columns = (
        ("folder", "分组", 205),
        ("total", "总数", 58),
        ("active", "执行中", 75),
        ("wait", "等待", 66),
        ("pause", "暂停", 66),
        ("check", "需核对", 78),
        ("done", "轮次结束", 90),
        ("stopped", "停止/取消", 92),
    )
    tree = ttk.Treeview(
        body, columns=[key for key, _, _ in columns],
        show="headings", selectmode="browse", height=6,
    )
    install_aux_table_colors(tree)
    scrollbar = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scrollbar.set)
    tree.pack(side="left", fill="both", expand=True)
    scrollbar.pack(side="right", fill="y")
    for key, label, width in columns:
        anchor = "w" if key == "folder" else "e"
        tree.heading(key, text=label, anchor=anchor)
        tree.column(key, width=width, minwidth=45,
                    anchor=anchor,
                    stretch=key == "folder")

    buckets = {
        "running": 1, "sending": 1, "wait": 2, "pause": 3,
        "check": 4, "done": 5, "stop": 6, "cancel": 6,
    }
    folders = {}

    def open_folder(event):
        if tree.identify_region(event.x, event.y) != "cell":
            return
        row = tree.identify_row(event.y)
        if row in folders:
            select_folder(folders[row])

    def open_selected(_event):
        selection=tree.selection()
        if selection and selection[0] in folders:
            select_folder(folders[selection[0]])
            return "break"

    tree.bind("<Double-1>", open_folder)
    tree.bind("<Return>", open_selected)
    previous_groups=None

    def refresh():
        nonlocal previous_groups
        selected = tree.selection()
        previous = folders.get(selected[0]) if selected else None
        top=tree.yview()[0]
        groups = {}
        for job in store.current_jobs():
            folder = job.get("folder") or ""
            counts = groups.setdefault(folder, [0] * 7)
            counts[0] += 1
            bucket = buckets.get(job.get("state"))
            if bucket is not None:
                counts[bucket] += 1

        if groups==previous_groups:
            return
        previous_groups=groups
        rows = tree.get_children()
        if rows:
            tree.delete(*rows)
        folders.clear()
        for index,folder in enumerate(sorted(groups,key=lambda value:(bool(value),value.casefold(),value))):
            counts=groups[folder]
            tone=("attention" if counts[4] else "active" if counts[1] else
                  "done" if counts[0] and counts[0]==counts[5] else "neutral")
            row=tree.insert("", "end", iid="folder:"+folder,
                            values=(folder or "\u672a\u5206\u7ec4", *counts),
                            tags=(aux_table_tag(tone,index),))
            folders[row] = folder
            if previous == folder:
                tree.selection_set(row)
                tree.focus(row)
        tree.yview_moveto(top)

    refresh()
    return refresh
