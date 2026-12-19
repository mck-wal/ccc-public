from datetime import datetime
from .clock_ui import format_dt, format_ts
from tkinter import messagebox, ttk
from .token_display import compact, compact_with_exact


def build(parent, store, open_note):
    """Build the context observations table and return its refresh callback."""
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    hint=ttk.Label(frame,text="根据近期请求估算，非官方实时占用。双击会话或按 Enter 交接；Shift+双击占比/Token 列查看精确数。")
    hint.pack(fill="x", padx=4, pady=(2, 4))
    hint.bind("<Configure>",lambda event:hint.configure(wraplength=max(80,event.width-8)))
    body = ttk.Frame(frame)
    body.pack(fill="both", expand=True)
    columns = ("title", "model", "usage", "compactions", "time")
    table = ttk.Treeview(body, columns=columns, show="headings", height=5,
                         selectmode="browse")
    for key, title, width, minimum in zip(
        columns, ("会话", "模型", "估计占比 / Token", "近期压缩次数", "观测时间"),
        (230, 135, 195, 105, 150), (90, 80, 150, 95, 130),
    ):
        anchor = "e" if key in ("usage", "compactions") else "w"
        table.heading(key, text=title, anchor=anchor)
        table.column(key, width=width, minwidth=minimum, stretch=key == "title",
                     anchor=anchor)
    scrollbar = ttk.Scrollbar(body, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    table.pack(side="left", fill="both", expand=True)
    table.tag_configure("warning", foreground="#9C3500", background="#FFF0DC")
    rows = {}
    previous = None

    def refresh():
        nonlocal previous
        data = store.context_rows()
        if previous == data:
            return
        previous = data
        selected = table.selection()
        focused = table.focus()
        top = table.yview()[0]
        rows.clear()
        table.delete(*table.get_children())
        for row in data:
            key = str(row["thread_id"])
            rows[key] = row
            used, window = row["used"], row["window"]
            ratio = used / window if used is not None and window and window > 0 else None
            tokens = compact(used)
            capacity = compact(window)
            usage = f'{ratio:.1%}' if ratio is not None else "未知"
            usage += f' / {tokens}/{capacity}'
            count = f'{"≥" if row["truncated"] else ""}{row["compactions"]}'
            ts = row["ts"]
            stamp = format_ts(ts,"%Y-%m-%d %H:%M:%S") if ts is not None else "—"
            table.insert("", "end", iid=key, values=(
                row["title"] or key, row["model"] or "—", usage, count, stamp),
                tags=("warning",) if ratio is not None and ratio >= 0.8 else ())
        table.yview_moveto(top)
        if selected and table.exists(selected[0]):
            table.selection_set(selected[0])
        if focused and table.exists(focused):
            table.focus(focused)

    def on_double_click(event):
        if table.identify_region(event.x, event.y) == "cell":
            row = rows.get(table.identify_row(event.y))
            if row is not None:
                open_note(row)

    def on_exact_double_click(event):
        if table.identify_region(event.x, event.y) != "cell" or table.identify_column(event.x) != "#3":
            return
        row = rows.get(table.identify_row(event.y))
        if row is None:
            return
        used, window = row["used"], row["window"]
        used_text = f"已用 Token  {compact_with_exact(used)}"
        window_text = f"上下文窗口 Token  {compact_with_exact(window)}"
        messagebox.showinfo(
            "精确 Token 数量",
            f"{used_text}\n{window_text}",
            parent=frame,
        )
        return "break"

    def on_enter(_event):
        selected=table.selection()
        row=rows.get(selected[0]) if selected else None
        if row is not None:
            open_note(row)
            return "break"

    table.bind("<Return>",on_enter)
    table.bind("<Double-1>", on_double_click)
    table.bind("<Shift-Double-1>", on_exact_double_click)
    refresh()
    return refresh
