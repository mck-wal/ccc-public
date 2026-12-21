"""Native CCC editor for a one-shot follow-up in a completed original thread."""
from queue import Empty, SimpleQueue
from threading import Thread
from time import time
import tkinter as tk
from tkinter import ttk

from .clock_ui import format_ts, INPUT_HINT
from .dashboard import BG, FONT, GOLD, INK, PANEL, SOFT
from .dialog_position import show_centered
from .rules_picker import parse_session_paste
from .schedule_fields import parse_local
from .typography import font


def _register(store, thread_id, prompt, due, out):
    from .original_appointment import book
    from .rpc import Rpc
    from .sessions import inspect_thread

    try:
        with Rpc(isolated=True) as rpc:
            current=inspect_thread(rpc,thread_id)
            previous=current.get("turn_id")
            if current.get("thread_id")!=thread_id or current.get("status")!="completed" or not previous:
                raise ValueError("只可给已完成且当前没有运行中的原会话追加预约。")
            title=(store.titles.get(thread_id) or "").strip() or f"原会话 {thread_id[-8:]}"
            job=book(store,rpc,thread_id=thread_id,expected_turn_id=previous,
                     title=title,prompt=prompt,not_before=due)
            if job is None:
                raise ValueError("这个原会话已有任务或待确认回执，本次未新增预约。")
        out.put((job,""))
    except PermissionError:
        out.put((None,"无法确认原会话归属或当前授权，未保存。请刷新额度并核对会话。"))
    except ValueError as exc:
        out.put((None,str(exc) if any("\u4e00"<=c<="\u9fff" for c in str(exc)) else
                 "无法核对原会话或时间，未保存。请检查链接、模型和工作目录。"))
    except Exception:
        out.put((None,"Codex 读取暂不可用，未确认预约；请先看任务中心是否已存在，再重试。"))


def _default_due(store, now):
    quota=store.get("quota")
    sampled=store.get("last_probe")
    if (type(sampled) not in (int,float) or not 0<=now-sampled<=180
            or not isinstance(quota,dict) or quota.get("account")!=store.get("account") or not quota.get("account")
            or quota.get("pool")!=store.get("pool")):
        return None
    return max((quota[key+"_reset"] for key in ("five","week")
                if type(quota.get(key+"_used")) in (int,float) and quota[key+"_used"]>=100
                and type(quota.get(key+"_reset")) is int and quota[key+"_reset"]>now),default=None)


def show(parent, store, on_saved, *, register=_register):
    win=tk.Toplevel(parent,bg=PANEL)
    win.withdraw()
    win.transient(parent)
    win.title("预约已有会话")
    win.columnconfigure(0,weight=1)
    win.rowconfigure(4,weight=1)
    def text(value,row,*,strong=False):
        field=tk.Label(win,text=value,anchor="w",justify="left",bg=PANEL,fg=INK if strong else SOFT,
                       font=font("section" if strong else "caption"))
        field.grid(row=row,column=0,sticky="ew",padx=16,pady=(6,2))
        return field
    text("粘贴原 Codex 会话链接或 ID",0,strong=True)
    link=ttk.Entry(win)
    link.grid(row=1,column=0,sticky="ew",padx=16,pady=(0,8))
    text("到最早发送时间且两项额度均可用时，在原会话中发送；不会新开对话。",2)
    opts=ttk.Frame(win)
    opts.grid(row=3,column=0,sticky="ew",padx=16,pady=5)
    opts.columnconfigure(1,weight=1)
    ttk.Label(opts,text="最早发送",padding=(0,0,10,0)).grid(row=0,column=0,sticky="w")
    due=ttk.Entry(opts)
    due.grid(row=0,column=1,sticky="ew")
    ttk.Label(opts,text=INPUT_HINT+" · 留空按额度可用时发送",foreground=SOFT).grid(row=1,column=1,sticky="w")
    default=_default_due(store,time())
    if default:
        due.insert(0,format_ts(((default+59)//60)*60,"%Y-%m-%d %H:%M"))
    body=tk.Frame(win,bg=BG)
    body.grid(row=4,column=0,sticky="nsew",padx=16,pady=(3,0))
    body.rowconfigure(1,weight=1)
    body.columnconfigure(0,weight=1)
    tk.Label(body,text="要发给这个会话的内容",bg=BG,fg=INK,font=font("label"),
             anchor="w").grid(row=0,column=0,sticky="ew",padx=8,pady=(4,0))
    prompt=tk.Text(body,bg=BG,fg=INK,insertbackground=INK,padx=8,pady=5,height=7,wrap="word",bd=0)
    prompt.grid(row=1,column=0,sticky="nsew")
    bar=ttk.Scrollbar(body,orient="vertical",command=prompt.yview)
    bar.grid(row=1,column=1,sticky="ns")
    prompt.configure(yscrollcommand=bar.set)
    status=text("",5)
    status.configure(fg=GOLD,wraplength=560)
    footer=ttk.Frame(win)
    footer.grid(row=6,column=0,sticky="ew",padx=16,pady=(3,12))
    saving=False
    def cancel():
        if not saving:
            win.destroy()
    win.protocol("WM_DELETE_WINDOW",cancel)
    win.bind("<Escape>",lambda _:cancel())
    back=ttk.Button(footer,text="取消",style="Quiet.TButton",command=cancel)
    back.pack(side="right",padx=(6,0))
    def save():
        nonlocal saving
        if saving:
            return
        try:
            ids=parse_session_paste(link.get())
            if len(ids)!=1:
                raise ValueError("请填写一个原会话链接或 ID。")
            value=prompt.get("1.0","end-1c").strip()
            if not value:
                raise ValueError("请填写要预约发送的内容。")
            at=parse_local(due.get().strip()) if due.get().strip() else int(time())
            if due.get().strip() and at<=time():
                raise ValueError("请填未来时间；留空可在额度可用时发送。")
        except ValueError as exc:
            status.configure(text=str(exc))
            return
        saving=True
        status.configure(text="正在核对原会话和最后完成的轮次…")
        apply.configure(state="disabled")
        back.configure(state="disabled")
        out=SimpleQueue()
        Thread(target=register,args=(store,ids[0],value,at,out),
               daemon=True,name="CCC original appointment verification").start()
        def poll():
            nonlocal saving
            if not win.winfo_exists():
                return
            try:
                job,msg=out.get_nowait()
            except Empty:
                win.after(90,poll)
                return
            if job:
                win.destroy()
                on_saved(job)
            else:
                saving=False
                back.configure(state="normal")
                apply.configure(state="normal")
                status.configure(text=msg)
        win.after(90,poll)
    apply=ttk.Button(footer,text="核对并预约",style="Primary.TButton",command=save)
    apply.pack(side="right")
    show_centered(win,parent,(640,500))
    win.minsize(410,385)
    link.focus_set()
    return win
