"""Opt-in desktop integration. Codex itself owns the separate trust review."""
from pathlib import Path
import json
import os
import sys
import time
import tempfile
import tkinter as tk
from tkinter import ttk,messagebox
from .closing import PROMPT
from .dashboard import FONT,SOFT,PANEL,INK,BLUE


def register(path,python,script):
    if path.is_symlink() or not python.is_file() or not script.is_file():
        raise ValueError("请检查配置文件及 Python 路径。")
    raw=path.read_bytes() if path.exists() else None
    data=json.loads(raw.decode("utf-8-sig")) if raw is not None else {}
    if not isinstance(data,dict) or not isinstance(data.get("hooks",{}),dict):
        raise ValueError("现有配置格式不兼容。")
    rows=data.setdefault("hooks",{}).setdefault("PostToolUse",[])
    if not isinstance(rows,list):
        raise ValueError("现有工具钩子格式不兼容。")
    command=f'"{python}" -I -B "{script}"'
    for group in rows:
        for item in group.get("hooks",[]):
            old=item.get("command","")
            if old==command:
                return "已经登记。"
            if "wrap_hook.py" in old:
                raise ValueError("已有另一处收尾钩子，请先在 Codex 中核对。")
    rows.append({"hooks":[{"type":"command","command":command,"timeout":3}]})
    content=(json.dumps(data,indent=2,ensure_ascii=False)+"\n").encode("utf-8")
    if raw is not None:
        backup=path.with_name("hooks.before-ccc-"+str(time.time_ns())+".json")
        with backup.open("xb") as f:
            f.write(raw)
        if backup.read_bytes()!=raw:
            raise IOError("备份未校验")
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        tmp=Path(stream.name)
        stream.write(content)
    try:
        if raw is None:
            tmp.rename(path)
        else:
            if path.read_bytes()!=raw:
                raise ValueError("配置已发生变化，请重试。")
            os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
    return "已登记。" + (f" 原文件备份在 {backup.name}。" if raw is not None else "")


def build(parent,store,wake,enabled,toggle):
    line=ttk.Frame(parent)
    line.pack(fill="x",pady=(4,9))
    ttk.Checkbutton(line,text="低额度时发送收尾提醒",variable=enabled,command=toggle).pack(side="left")
    ttk.Label(line,text="五小时剩余不超过").pack(side="left",padx=(30,6))
    threshold=tk.StringVar(parent,str(store.get("wrap_at")))
    ttk.Spinbox(line,textvariable=threshold,from_=1,to=25,width=4).pack(side="left")
    ttk.Label(line,text="%   ·   每个会话每个窗口一次").pack(side="left",padx=6)
    ttk.Label(parent,text="CCC 托管的运行中任务",font=(FONT,11,"bold")).pack(anchor="w",pady=(4,5))
    ttk.Label(parent,foreground=SOFT,text="向原轮次追加下方提示。暂停调度、额度耗尽、读数失效或会话被排除时不发。").pack(anchor="w")
    editor=tk.Text(parent,wrap="word",height=4,bd=0,padx=12,pady=10,font=(FONT,10),undo=True)
    editor.pack(fill="x",pady=10)
    editor.insert("1.0",store.get("wrap_prompt"))
    bar=ttk.Frame(parent)
    bar.pack(fill="x")
    feedback=ttk.Label(bar,foreground=BLUE)
    def save():
        try:
            value=int(threshold.get())
            if not 1<=value<=25:
                raise ValueError
        except ValueError:
            return feedback.configure(text="请输入 1 至 25 的整数")
        text=editor.get("1.0","end-1c").strip()
        if not text or len(text)>2000:
            return feedback.configure(text="提示词需要 1 至 2000 个字符")
        store.set(wrap_at=value,wrap_prompt=text)
        feedback.configure(text="已保存")
        wake(True)
    def reset():
        threshold.set("5")
        editor.delete("1.0","end")
        editor.insert("1.0",PROMPT)
        feedback.configure(text="保存后生效")
    ttk.Button(bar,text="保存设置",style="Primary.TButton",command=save).pack(side="left")
    ttk.Button(bar,text="恢复默认",command=reset).pack(side="left",padx=8)
    feedback.pack(side="left")
    ttk.Label(parent,text="手动打开的 Codex 项目",font=(FONT,11,"bold")).pack(anchor="w",pady=(21,6))
    ttk.Label(parent,foreground=SOFT,justify="left",
        text="默认仅托盘提醒。可选接入会在下一次工具完成时提供固定收尾提示，纯文字轮次无法触发。\n需在 Codex 设置中审核并信任该钩子。不会自动批准、重启或更改权限。").pack(anchor="w")
    def install():
        path=Path(os.getenv("CODEX_HOME") or Path.home()/".codex")/"hooks.json"
        if not messagebox.askyesno("接入手动项目",f"将在 {path} 登记本地 PostToolUse 钩子。\n"
            "每次工具完成后运行一次短检查，不保存工具内容。已有配置会先备份。是否继续？",parent=parent):
            return
        try:
            result=register(path,Path(sys.executable).with_name("python.exe"),Path(__file__).with_name("wrap_hook.py").resolve())
        except Exception as exc:
            return messagebox.showerror("登记未完成","请核对 hooks.json，错误类型 "+type(exc).__name__,parent=parent)
        messagebox.showinfo("等待审核",result+"\n请在 Codex 设置 → Hooks 中审核。",parent=parent)
    ttk.Button(parent,text="登记可选钩子",command=install).pack(anchor="w",pady=10)
