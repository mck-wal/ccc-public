from datetime import datetime
from .clock_ui import format_dt, format_ts
from tkinter import ttk

from .follow import add, remove, view


def build(parent, store, wake):
    page = ttk.Frame(parent)
    page.pack(fill="both", expand=True)
    bar = ttk.Frame(page)
    bar.pack(fill="x", padx=8, pady=8)
    ttk.Label(bar,text="对话链接或 ID").pack(side="left",padx=(0,8))
    entry = ttk.Entry(bar)
    entry.pack(side="left", fill="x", expand=True)
    error = ttk.Label(page, text="")
    error.pack(fill="x", padx=8)
    body=ttk.Frame(page)
    body.pack(fill="both",expand=True,padx=8,pady=4)
    table = ttk.Treeview(body, columns=("id", "model", "state", "time"), show="headings", height=10, selectmode="browse")
    for key, title, width in (("id", "对话 ID（后12位）", 150), ("model", "模型", 150), ("state", "最近记录", 300), ("time", "记录时间", 150)):
        table.heading(key, text=title, anchor="w")
        table.column(key, width=width, anchor="w")
    ybar=ttk.Scrollbar(body,orient="vertical",command=table.yview)
    xbar=ttk.Scrollbar(body,orient="horizontal",command=table.xview)
    table.configure(yscrollcommand=ybar.set,xscrollcommand=xbar.set)
    table.grid(row=0,column=0,sticky="nsew")
    ybar.grid(row=0,column=1,sticky="ns")
    xbar.grid(row=1,column=0,sticky="ew")
    body.rowconfigure(0,weight=1)
    body.columnconfigure(0,weight=1)
    status = ttk.Label(page, text="最后检查时间：待检查")
    status.pack(fill="x", padx=8, pady=(4, 0))
    ttk.Label(page, text="仅在本机读取最近活动和完整轮次用量，不会发送消息。最近记录不表示仍在运行。", wraplength=900).pack(fill="x", padx=8, pady=6)

    def add_item():
        try:
            add(store, entry.get().strip())
            entry.delete(0, "end")
            error.config(text="")
            wake()
            refresh()
        except ValueError as exc:
            error.config(text=str(exc))

    def remove_item():
        selected = table.selection()
        if not selected:
            error.config(text="请先选择要停止跟踪的对话。")
            return
        try:
            remove(store, selected[0])
            error.config(text="")
            wake()
            refresh()
        except ValueError as exc:
            error.config(text=str(exc))

    def add_from_keyboard(_event):
        add_item()
        return "break"

    entry.bind("<Return>",add_from_keyboard)
    ttk.Button(bar, text="添加跟踪", style="Primary.TButton", command=add_item).pack(side="left", padx=(8, 0))
    ttk.Button(bar, text="停止跟踪", command=remove_item).pack(side="left", padx=(6, 0))

    previous=None
    def refresh():
        nonlocal previous
        selected = table.selection()
        keep = selected[0] if selected else None
        rows = view(store)[:10]
        if rows==previous:
            return
        previous=rows
        x,y=table.xview()[0],table.yview()[0]
        focused=table.focus()
        table.delete(*table.get_children())
        for row in rows:
            tid, ts = str(row["tid"]), float(row.get("ts", 0) or 0)
            stamp = format_ts(ts,"%Y-%m-%d %H:%M:%S") if ts > 0 else "待核对"
            table.insert("", "end", iid=tid, values=(tid[-12:], row.get("model", "未知"), row.get("state", ""), stamp))
        if keep and table.exists(keep):
            table.selection_set(keep)
        if focused and table.exists(focused):
            table.focus(focused)
        table.xview_moveto(x)
        table.yview_moveto(y)
        checked = max((float(row.get("checked", 0) or 0) for row in rows), default=0)
        label = format_ts(checked,"%Y-%m-%d %H:%M:%S") if checked > 0 else "待检查"
        status.config(text=f"最后检查时间：{label}")

    refresh()
    return refresh
