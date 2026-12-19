"""Compose a queue of independently prompted conversations, without sending on preview."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path
import sqlite3
from . import chain, schedule_fields, split_steps
from .dialog_position import show_centered

def open_chain(root,store,wake):
    catalog=store.get("catalog")
    win=tk.Toplevel(root,bg="#1b2230",padx=16,pady=12)
    win.withdraw()
    win.title("创建任务链 · CCC")
    win.transient(root)
    def line():
        frame=ttk.Frame(win)
        frame.pack(fill="x",pady=4)
        return frame
    def label(text):
        ttk.Label(win,text=text,wraplength=710).pack(anchor="w",pady=3)
    label("每步第一行写标题，下一行起写任务。步骤之间用单独一行 --- 分隔。")
    label("每步新建一个对话。前一轮正常结束后才继续，不检查成果质量。需要交接时请在任务中写明共享文件路径。")
    path=tk.StringVar(win,str(Path.home()/"Documents"/"Codex"))
    folder=line()
    ttk.Label(folder,text="共用目录  ").pack(side="left")
    ttk.Entry(folder,textvariable=path).pack(side="left",fill="x",expand=True)
    def choose():
        dest=filedialog.askdirectory(parent=win,mustexist=True)
        if dest:path.set(dest)
    ttk.Button(folder,text="选择",command=choose).pack(side="right")
    opts=schedule_fields.build(win,group="任务链",store=store)
    from . import presets
    saved=line()
    ttk.Label(saved,text="本地模板  ").pack(side="left")
    name=tk.StringVar(win)
    names=ttk.Combobox(saved,textvariable=name,values=list(store.get("presets")),width=21)
    names.pack(side="left")
    def manage(action):
        key=name.get().strip()
        try:
            if action=="save":
                if split_steps.split(source.get("1.0","end-1c"))!=[(s["title"],s["prompt"]) for s in steps]:
                    raise ValueError("先拆分并核对步骤。")
                exists=key in store.get("presets")
                if exists and not messagebox.askyesno("保存模板","覆盖已有模板？",parent=win):return
                presets.save(store,key,steps,overwrite=exists)
                status.set("已保存任务内容和模型。目录、时间及账户不随模板保存。")
            elif action=="load":
                items,missing=presets.load(store,key,catalog)
                if source.get("1.0","end-1c").strip() and not messagebox.askyesno("载入模板","替换当前输入内容？",parent=win):return
                source.delete("1.0","end")
                source.insert("1.0","\n---\n".join(s["title"]+"\n"+s["prompt"] for s in items))
                steps[:]=items
                preview.delete(*preview.get_children())
                for i in range(len(items)):render(i)
                status.set(f"请为第 {missing} 步重新选择模型或强度。" if missing else "模板已载入，请核对执行目录和时间。")
            elif messagebox.askyesno("删除模板","删除所选本地模板？已加入的任务不变。",parent=win):
                presets.remove(store,key)
                name.set("")
            names.configure(values=list(store.get("presets")))
        except ValueError as exc:
            status.set(str(exc))
    for action,text in (("load","载入"),("save","保存模板"),("remove","删除")):
        ttk.Button(saved,text=text,command=lambda a=action:manage(a)).pack(side="left",padx=3)
    source=tk.Text(win,width=74,height=8,font=("Microsoft YaHei UI",10),wrap="word",undo=True,bd=1,relief="solid")
    source.pack(fill="both",expand=True,pady=5)
    model=tk.StringVar(win,"gpt-6.3-astra" if "gpt-6.3-astra" in catalog else next(iter(catalog)))
    effort=tk.StringVar(win)
    settings=line()
    def combo(var,values,width):
        c=ttk.Combobox(settings,textvariable=var,values=list(values),width=width,state="readonly")
        c.pack(side="left",padx=(0,8))
        return c
    models=combo(model,catalog,22)
    levels=combo(effort,[],11)
    def sync(*_):
        choices=catalog[model.get()]
        levels.configure(values=choices)
        effort.set("high" if "high" in choices else choices[0])
    sync()
    models.bind("<<ComboboxSelected>>",sync)
    preview=ttk.Treeview(win,columns=("i","title","model","effort"),show="headings",height=5)
    for key,title,width in zip(preview["columns"],("顺序","任务","原生模型","强度"),(60,300,190,90)):
        preview.column(key,width=width,anchor="w")
        preview.heading(key,text=title,anchor="w")
    panel=ttk.Frame(win)
    panel.pack(fill="both",expand=True,pady=5)
    scroll=ttk.Scrollbar(panel,command=preview.yview)
    preview.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    preview.pack(in_=panel,side="left",fill="both",expand=True)
    steps=[]
    status=tk.StringVar(win,"先选择默认模型，再预览。可按 Ctrl 或 Shift 选择多步并单独指定模型。")
    ttk.Label(win,textvariable=status).pack(anchor="w")
    def render(i):
        step=steps[i]
        values=(i+1,step["title"],step["model"],step["effort"])
        if preview.exists(str(i)):
            preview.item(str(i),values=values)
        else:
            preview.insert("","end",iid=str(i),values=values)
    def parse():
        try:
            pairs=split_steps.split(source.get("1.0","end-1c"))
        except ValueError as exc:
            status.set(str(exc))
            return
        previous={(s["title"],s["prompt"]):(s["model"],s["effort"]) for s in steps}
        steps.clear()
        preview.delete(*preview.get_children())
        for i,(title,text) in enumerate(pairs):
            m,e=previous.get((title,text),(model.get(),effort.get()))
            steps.append(dict(title=title,prompt=text,model=m,effort=e))
            render(i)
        status.set(f"共 {len(steps)} 步 · 选中行后可更改模型，以表格中显示的配置为准。")
    def assign():
        if not preview.selection():
            status.set("请先选中要更改的步骤。")
        for idx in preview.selection():
            steps[int(idx)].update(model=model.get(),effort=effort.get())
            render(int(idx))
    ttk.Button(settings,text="拆分预览",command=parse).pack(side="left")
    ttk.Button(settings,text="应用到选中步骤",command=assign).pack(side="left",padx=6)
    review=tk.BooleanVar(win,False)
    ttk.Checkbutton(win,text="逐步确认成果（上一步结束后，双击下一项人工放行）",
                    variable=review).pack(anchor="w")
    def save():
        try:
            pairs=split_steps.split(source.get("1.0","end-1c"))
            if pairs!=[(s["title"],s["prompt"]) for s in steps]:
                raise ValueError("任务内容已变化，请重新拆分并核对预览。")
            common=opts()
            rows=[dict(s,cwd=path.get().strip(),**common) for s in steps]
            ids=chain.enqueue(store,rows,review=review.get())
        except (ValueError,sqlite3.Error,OSError) as exc:
            messagebox.showerror("无法加入队列",str(exc),parent=win)
            return
        store.log(f"已加入 {len(ids)} 步任务链，编号 #{ids[0]} 至 #{ids[-1]}")
        wake(True)
        win.destroy()
    bottom=line()
    ttk.Label(bottom,text="已开启自动执行预约，到时间即可提交。" if store.get("queue") and not store.get("paused") else "当前只保存，启用「自动执行已预约的新对话」并解除暂停后才会调度。").pack(side="left")
    ttk.Button(bottom,text="确认加入任务队列",style="Primary.TButton",command=save).pack(side="right")
    show_centered(win,root)
    win.grab_set()
    return win
