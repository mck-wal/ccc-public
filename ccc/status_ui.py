import tkinter as tk
from .dialog_position import show_centered

def show(root, get_text):
    win = tk.Toplevel(root)
    win.withdraw()
    win.title("后台状态")
    frame = tk.Frame(win); frame.pack(fill="both", expand=True, padx=10, pady=10)
    view = tk.Text(frame, wrap="word", state="disabled",height=9,width=48,font=("Microsoft YaHei UI",10),padx=12,pady=10)
    bar = tk.Scrollbar(frame, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y"); view.pack(side="left", fill="both", expand=True)
    status = tk.Label(win, text="", anchor="w"); status.pack(fill="x", padx=10)
    buttons = tk.Frame(win); buttons.pack(side="bottom",before=frame,fill="x",padx=10,pady=8)
    status.pack_configure(side="bottom",before=frame)
    state, timer = {"text": None}, {"id": None}
    def update():
        try: value = str(get_text())
        except Exception as exc:
            status.config(text=f"更新失败 · {type(exc).__name__}")
            return
        if value != state["text"]:
            pos = view.yview()
            view.config(state="normal"); view.delete("1.0", "end"); view.insert("1.0", value)
            view.config(state="disabled"); view.yview_moveto(pos[0]); state["text"] = value
        status.config(text="显示已更新")
    def copy():
        if not state["text"]:
            return
        try:
            win.clipboard_clear()
            win.clipboard_append(state["text"])
            status.config(text="复制成功")
        except tk.TclError:
            status.config(text="剪贴板暂时不可用")
    def refresh():
        update(); timer["id"] = win.after(5000, refresh)
    def close():
        if timer["id"] is not None:
            try: win.after_cancel(timer["id"])
            except tk.TclError: pass
        timer["id"] = None
        win.destroy()
    tk.Button(buttons, text="复制状态", command=copy).pack(side="left")
    tk.Button(buttons, text="更新显示", command=update).pack(side="left", padx=6)
    tk.Button(buttons, text="关闭", command=close).pack(side="right")
    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Escape>",lambda _event:close())
    update(); timer["id"] = win.after(5000, refresh)
    show_centered(win,root,(760,480))
    return win
