from datetime import datetime
from .clock_ui import format_dt, format_ts
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from .restore import preview, apply
from .appointment import title_preview, model_label
from .dialog_position import show_centered, wrap_to


def _format_due(value):
    if value == 0: return "立即"
    if isinstance(value, (int, float)):
        try: return format_ts(value)
        except (OSError, OverflowError, ValueError): pass
    return str(value)


def open_restore(root, store, wake):
    win = tk.Toplevel(root)
    win.withdraw()
    win.title("恢复预约")
    win.minsize(680, 380)
    ttk.Label(win, text="选择本地 .sqlite3 备份，先预览可恢复的预约。").pack(anchor="w", padx=12, pady=(12, 6))
    notice = "仅导入未关联会话的等待/暂停普通预约。恢复后全部暂停，不替换原数据，不恢复周期或自动开关，有依赖的任务会跳过。"
    help_label=ttk.Label(win,text=notice,wraplength=780,justify="left")
    help_label.pack(fill="x",padx=12,pady=(0,10))
    wrap_to(help_label,win,padding=24)
    frame = ttk.Frame(win)
    frame.pack(fill="both", expand=True, padx=12)
    cols = ("title", "model", "due", "id")
    tree = ttk.Treeview(frame, columns=cols, show="headings", height=12)
    for key, label, width in (("title", "标题", 250), ("model", "模型", 150), ("due", "原计划时间", 170), ("id", "原编号", 180)):
        tree.heading(key, text=label, anchor="w"); tree.column(key, width=width, anchor="w")
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    xscroll=ttk.Scrollbar(frame,orient="horizontal",command=tree.xview)
    tree.configure(yscrollcommand=scroll.set,xscrollcommand=xscroll.set)
    xscroll.pack(side="bottom",fill="x")
    scroll.pack(side="right",fill="y")
    tree.pack(fill="both",expand=True)
    status = ttk.Label(win, text="尚未选择备份。")
    status.pack(anchor="w", padx=12, pady=8)
    state = {"rows": []}

    def choose():
        filename = filedialog.askopenfilename(parent=win, title="选择 SQLite 备份", filetypes=[("SQLite 备份 (*.sqlite3)", "*.sqlite3")])
        if not filename: return
        for item in tree.get_children(): tree.delete(item)
        state["rows"] = []
        restore_button.configure(state="disabled")
        try:
            rows, skipped = preview(store, filename)
            for row in rows:
                tree.insert("", "end", values=(title_preview(row), model_label(row), _format_due(row.get("due")), row.get("id", "")))
            state["rows"] = rows
            status.configure(text=f"可导入 {len(rows)} 项，跳过 {skipped} 项。")
            restore_button.configure(state="normal" if rows else "disabled")
        except Exception as exc:
            status.configure(text="预览失败。")
            messagebox.showerror("预览失败", str(exc)[:200], parent=win)

    def restore():
        rows = state["rows"]
        if not rows: return
        prompt = "将仅导入未关联会话的等待/暂停普通预约，全部设为暂停。原数据不会被替换，也不会恢复周期或自动开关，有依赖的任务会跳过。\n\n确认导入吗？"
        if not messagebox.askyesno("确认恢复", prompt, default="no", parent=win):
            return
        try:
            added = apply(store, rows)
        except Exception as exc:
            messagebox.showerror("恢复失败", str(exc)[:200], parent=win)
            return
        state["rows"] = []
        restore_button.configure(state="disabled")
        status.configure(text=f"恢复完成，实际新增 {added} 项。")
        try: wake()
        except Exception as exc:
            messagebox.showwarning("已导入", f"实际新增 {added} 项，刷新提示失败：{str(exc)[:120]}", parent=win)
        else: messagebox.showinfo("恢复完成", f"实际新增 {added} 项。", parent=win)

    buttons = ttk.Frame(win)
    buttons.pack(side="bottom",before=frame,fill="x",padx=12,pady=(0,12))
    status.pack_configure(side="bottom",before=frame)
    ttk.Button(buttons, text="选择备份…", command=choose).pack(side="left")
    restore_button = ttk.Button(buttons, text="确认导入", style="Primary.TButton", command=restore, state="disabled")
    restore_button.pack(side="left", padx=8)
    ttk.Button(buttons, text="关闭", command=win.destroy).pack(side="right")
    win.bind("<Escape>",lambda _event:win.destroy())
    show_centered(win,root,(820,500))
    return win
