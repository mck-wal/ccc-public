from datetime import datetime
from .clock_ui import format_dt, format_ts
import tkinter as tk
from tkinter import ttk
from .dialog_position import show_centered, wrap_to


def show(root, store, jid, summary, sent, pending, request_check,approve=None,*,thread_id=None):
    win = tk.Toplevel(root)
    win.withdraw()
    win.title(f"任务 #{jid} · 详情")
    tabs = ttk.Notebook(win)
    details = ttk.Frame(tabs, padding=10)
    sent_tab = ttk.Frame(tabs, padding=10)
    tabs.add(details, text="详情与轨迹")
    tabs.add(sent_tab, text="已发送正文")
    tabs.pack(fill="both", expand=True)

    actions = ttk.Frame(details)
    actions.pack(fill="x", pady=(0, 8))
    body = tk.Text(details, wrap="word", height=9)
    body.insert("1.0", summary or "")
    body.configure(state="disabled")
    body.pack(fill="both", expand=True)
    def copy_text(widget):
        win.clipboard_clear()
        win.clipboard_append(widget.get("1.0", "end-1c"))
    ttk.Button(actions, text="复制详情", command=lambda: copy_text(body)).pack(side="left")
    if thread_id:
        from .thread_ids import _UUID_LINE
        if isinstance(thread_id,str) and _UUID_LINE.fullmatch(thread_id):
            def open_thread():
                import os
                try:
                    os.startfile("codex://threads/"+thread_id)
                except OSError:
                    from tkinter import messagebox
                    messagebox.showinfo("无法打开会话","请在 Codex 内按详情里的会话编号查看。",parent=win)
            ttk.Button(actions,text="打开会话",command=open_thread).pack(side="left",padx=4)
    caption=ttk.Label(details,text=pending or "以下为打开窗口时的记录",wraplength=460,justify="left")
    caption.pack(fill="x",before=body,pady=(0,6))
    wrap_to(caption,details,padding=20)
    if callable(request_check):
        check = ttk.Button(actions, text="立即只读复核")
        def run_check():
            check.configure(state="disabled")
            request_check()
        check.configure(command=run_check)
        check.pack(side="right")
    if callable(approve):
        def confirm():
            if approve():
                win.destroy()
        ttk.Button(actions,text="确认前一步成果",style="Primary.TButton",command=confirm).pack(side="right")

    ttk.Label(details, text="最近任务轨迹（最多 100 条）").pack(anchor="w", pady=(10, 4))
    table_frame = ttk.Frame(details)
    table_frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(table_frame, columns=("time", "state", "note"), show="headings")
    for col, title, width in (("time", "时间", 155), ("state", "状态", 110), ("note", "说明", 520)):
        tree.heading(col, text=title, anchor="w")
        tree.column(col, width=width, anchor="w")
    scroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
    hscroll=ttk.Scrollbar(table_frame,orient="horizontal",command=tree.xview)
    tree.configure(yscrollcommand=scroll.set,xscrollcommand=hscroll.set)
    hscroll.pack(side="bottom",fill="x")
    scroll.pack(side="right",fill="y")
    tree.pack(fill="both",expand=True)
    for event in store.timeline(jid)[:100]:
        stamp = format_ts(float(event["ts"]),"%Y-%m-%d %H:%M:%S")
        tree.insert("", "end", values=(stamp, event["state"], event["note"]))

    sent_actions = ttk.Frame(sent_tab)
    sent_actions.pack(fill="x", pady=(0, 8))
    sent_body = tk.Text(sent_tab, wrap="word")
    sent_body.insert("1.0", sent or "暂无已确认发送的内容")
    sent_body.configure(state="disabled")
    sent_body.pack(fill="both", expand=True)
    ttk.Button(sent_actions, text="复制完整已发送正文", state="normal" if sent else "disabled",
               command=lambda: copy_text(sent_body)).pack(side="left")
    win.bind("<Escape>",lambda _event:win.destroy())
    show_centered(win,root,(950,680))
    return win
