from .clock_ui import format_ts
from tkinter import messagebox, ttk
from .token_display import compact, compact_with_exact
from .ui_style import aux_table_tag, install_aux_table_colors


def build(parent, store, open_note):
    """Build the context observations table and return its refresh callback."""
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    hint=ttk.Label(frame,text="根据近期请求估算，非官方实时占用。双击会话或按 Enter 交接；Shift+双击占比/Token 列查看精确数。")
    hint.pack(fill="x", padx=4, pady=(2, 4))
    hint.bind("<Configure>",lambda event:hint.configure(wraplength=max(80,event.width-8)))
    body = ttk.Frame(frame)
    body.pack(fill="both", expand=True)
    columns = ("title", "model", "ratio", "used", "capacity", "compactions", "time")
    table = ttk.Treeview(body,columns=columns,show="headings",height=5,selectmode="browse")
    install_aux_table_colors(table)
    for key,title,width,minimum in zip(
        columns,("\u4f1a\u8bdd", "\u6a21\u578b", "\u4f30\u8ba1\u5360\u6bd4", "\u5df2\u7528 Token",
                 "\u7a97\u53e3\u4e0a\u9650", "\u8fd1\u671f\u538b\u7f29", "\u89c2\u6d4b\u65f6\u95f4"),
        (210,145,84,105,105,80,165),(85,95,80,92,92,74,142),
    ):
        anchor = "w" if key in ("title","model","time") else "center" if key=="compactions" else "e"
        table.heading(key,text=title,anchor=anchor)
        table.column(key,width=width,minwidth=minimum,stretch=key=="title",anchor=anchor)
    vertical=ttk.Scrollbar(body,orient="vertical",command=table.yview)
    horizontal=ttk.Scrollbar(body,orient="horizontal",command=table.xview)
    table.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
    table.grid(row=0,column=0,sticky="nsew")
    vertical.grid(row=0,column=1,sticky="ns")
    horizontal.grid(row=1,column=0,sticky="ew")
    body.rowconfigure(0,weight=1)
    body.columnconfigure(0,weight=1)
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
        left,top = table.xview()[0],table.yview()[0]
        rows.clear()
        table.delete(*table.get_children())
        for index,row in enumerate(data):
            key = str(row["thread_id"])
            rows[key] = row
            used, window = row["used"], row["window"]
            ratio = used / window if used is not None and window and window > 0 else None
            tokens = compact(used)
            capacity = compact(window)
            usage = f'{ratio:.1%}' if ratio is not None else "未知"
            count = f'{"≥" if row["truncated"] else ""}{row["compactions"]}'
            ts = row["ts"]
            stamp = format_ts(ts,"%Y-%m-%d %H:%M:%S") if ts is not None else "—"
            tone="attention" if ratio is not None and ratio >= 0.8 else "neutral"
            table.insert("","end",iid=key,values=(row["title"] or key,row["model"] or "\u2014",
                         usage,tokens,capacity,count,stamp),tags=(aux_table_tag(tone,index),))
        table.xview_moveto(left)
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
        if table.identify_region(event.x, event.y) != "cell" or table.identify_column(event.x) not in ("#3","#4","#5"):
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
