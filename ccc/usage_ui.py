from datetime import datetime
import re
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from time import time
from .aggregate import summarize
from .trend import draw
from .hourly import hours
from .token_display import compact
from .usage_charts import range_bounds, usage_status_label
from .wheel_guard import register_scroll_area
from .typography import font as typefont, LABEL_INK
from .dashboard import PANEL, LINE, INK, SOFT, BLUE, GREEN, GOLD, FONT
from .clock_ui import format_ts, localize_dated_text
from .hover_help import help_badge


# Scope deliberately stays visual: family/source names never alter a model ID,
# usage measure, or accounting source. A stable group gets the same palette.
_TABLE_TONES = {
    "plain": ("#dce6ed", "#1b222a"),
    "stripe": ("#dce6ed", "#202934"),
    "astra": ("#b9d9ff", "#223449"),
    "sol": ("#aee5da", "#203a39"),
    "luna": ("#e0d1ff", "#362c48"),
    "web": ("#f2d4ad", "#3b2f2a"),
    "other": ("#d6e2ed", "#27323d"),
    "done": ("#aee8bc", "#263929"),
    "active": ("#b9d9ff", "#223449"),
    "failed": ("#ffbfc8", "#422a32"),
    "interrupted": ("#ffdbab", "#402f24"),
    "attention": ("#e6d0ff", "#3a2f49"),
}
_ROLE_TONE = {
    "普通对话": "plain", "Web 工作对话": "web",
    "原生子代理": "luna", "代理创建的对话": "sol", "CCC 托管": "active",
}
_TURN_TONE = {"completed": "done", "failed": "failed", "aborted": "interrupted"}
_RECOVERY_TONE = {
    "轮次结束": "active", "已启动": "active", "再次中断": "interrupted",
    "重试暂停": "interrupted", "停止": "interrupted", "发送前阻断": "failed",
    "提交未确认": "attention", "需核对": "attention",
}


def _model_group(model):
    model = str(model).strip().casefold()
    if model.startswith("chatgpt-web/"):
        return "Web 模型", "web"
    family = re.search(r"(?:^|[-_])(astra|sol|luna)(?:$|[-_])", model)
    if model.startswith("gpt-") and family:
        key = family[1]
        return key.title(), key
    return ("其他 GPT", "other") if model.startswith("gpt-") else ("其他 / 未标注", "other")


def elapsed(ms):
    if ms is None:
        return "—"
    if ms<1000:
        return f"{ms} 毫秒"
    if ms<60000:
        return f"{ms/1000:.1f} 秒"
    return f"{ms//60000}分{ms//1000%60:02}秒"


_DATE_PERIODS = {
    "今日": "今日",
    "近 7 天": "近 7 天",
    "近 30 天": "近 30 天",
    "全部": "全部历史",
}


def usage_date_bounds(label, *, now=None, start_date=None, end_date=None):
    """Resolve a usage period to inclusive local calendar dates."""
    return range_bounds(
        _DATE_PERIODS.get(label, label),
        now=now,
        start_date=start_date,
        end_date=end_date,
    )


def _filter_date_bounds(rows, since, until):
    """Apply the same half-open timestamp bounds to usage and quota rows."""
    selected = []
    for row in rows:
        try:
            timestamp = float(row.get("ts"))
        except (TypeError, ValueError, OverflowError):
            continue
        if (not since or timestamp >= since) and (until is None or timestamp < until):
            selected.append(row)
    return selected


def build(parent, store, wake=lambda:None):
    page = ttk.Frame(parent)
    page.pack(fill="both", expand=True)
    header=ttk.Frame(page)
    header.pack(fill="x",padx=12,pady=(7,3))
    tk.Label(header,text="统计与导出",bg=PANEL,fg=INK,font=(FONT,13,"bold")).pack(side="left")
    hint_slot=ttk.Frame(header)
    hint_slot.pack(side="left",padx=5)
    # Build an overlay only when this tab is first shown.
    def mount_help(_event):
        if not hint_slot.winfo_children():
            help_badge(hint_slot,"统计与导出",lambda:status.get()+"\n\n补录读取当前账户仍可访问的本地 Codex 日志，不会删除已存记录。CSV 不含会话标题和内容，不能用来恢复账本；如需备份统计，请在设置中点「备份任务与设置」。").pack()
    hint_slot.bind("<Map>",mount_help,add="+")
    options=ttk.Frame(page)
    options.pack(fill="x",padx=12,pady=(0,5))
    views={"模型汇总":"model","会话汇总":"thread","代理来源":"role","每日明细":"day",
           "轮次明细":"raw","每小时对照":"hour","Token 趋势":"tokens","剩余额度":"limits","续作结果":"recovery"}
    period=("今日", "近 7 天", "近 30 天", "全部")
    mode=tk.StringVar(parent,"模型汇总")
    span=tk.StringVar(parent,"近 7 天")
    for label,var,choices,width in (("视图",mode,views,10),("范围",span,period,9)):
        tk.Label(options,text=label,bg=PANEL,fg=SOFT,font=typefont("caption")).pack(side="left",padx=(0,4))
        ttk.Combobox(options,textvariable=var,values=list(choices),state="readonly",width=width).pack(side="left",padx=(0,8))
    def save_csv():
        from .usage_csv import export
        since,until=usage_date_bounds(span.get())
        account=store.get("account")
        path=filedialog.asksaveasfilename(parent=page,title="导出所选时段当前工作区的轮次与额度明细",
            defaultextension=".csv",filetypes=[("CSV 文件","*.csv")],
            initialfile=datetime.now().strftime("CCC-usage-%Y%m%d-%H%M%S.csv"))
        if path:
            try:
                usage_rows=_filter_date_bounds(store.workspace_usage(since,account=account),since,until)
                history_rows=_filter_date_bounds(store.history(since,account=account),since,until)
                n=export(path,usage_rows,history_rows)
            except FileExistsError:
                messagebox.showwarning("文件已存在","为避免覆盖，请选择新的文件名。",parent=page)
            except Exception as exc:
                messagebox.showerror("导出未完成",type(exc).__name__,parent=page)
            else:
                messagebox.showinfo("导出完成",f"共 {n} 条轮次和额度记录，已排除会话标题与内容。",parent=page)
    ttk.Button(options,text="导出 CSV",style="Primary.TButton",command=save_csv).pack(side="right")
    def backfill():
        if store.backfill.status()[0]:
            store.backfill.cancel()
        else:
            since,_=usage_date_bounds(span.get())
            if not store.backfill.request(store.get("account"),since):
                messagebox.showinfo("补录用量","请先刷新额度确认当前账户。",parent=page)
                return
            wake()
        refresh()
    load=ttk.Button(options,text="补录本时段",command=backfill)
    load.pack(side="right",padx=6)
    progress=tk.StringVar(master=page)
    notice=ttk.Label(options,textvariable=progress,foreground=GOLD,anchor="e")
    agents=tk.BooleanVar(parent,store.get("measure_agents"))
    def toggle():
        store.set(measure_agents=agents.get(),metrics_since=int(time()),users_since=store.get("users_since") or store.get("metrics_since"))
    ttk.Checkbutton(header,variable=agents,text="计入子代理和工作对话",command=toggle).pack(side="right")
    summary, status = tk.StringVar(master=page), tk.StringVar(master=page)
    deck=ttk.Frame(page)
    deck.pack(fill="x",padx=12,pady=(0,3))
    cards=[]
    for index,tint in enumerate((BLUE,GREEN,INK,GOLD)):
        deck.columnconfigure(index,weight=1,uniform="metric")
        card=tk.Frame(deck,bg="#1c242c",highlightthickness=1,highlightbackground=LINE)
        card.grid(row=0,column=index,sticky="nsew",padx=(0,6 if index<3 else 0))
        caption=tk.Label(card,bg="#1c242c",fg=LABEL_INK,font=typefont("label"),anchor="w")
        value=tk.Label(card,bg="#1c242c",fg=tint,font=(FONT,15,"bold"),anchor="w")
        caption.pack(fill="x",padx=9,pady=(2,0))
        value.pack(fill="x",padx=9,pady=(0,2))
        cards.append((caption,value))
    def metrics(*entries):
        for (caption,value),(label,number) in zip(cards,entries):
            caption.configure(text=label)
            value.configure(text=number)
    tk.Label(page,textvariable=summary,bg=PANEL,fg=SOFT,font=typefont("caption"),anchor="w").pack(fill="x",padx=12,pady=(1,2))

    box = ttk.Frame(page)
    box.pack(fill="both", expand=True, padx=12, pady=(0,6))
    cols = ("ts","title","model","input","cached","output","reasoning","total","duration","first","usage_status","family")
    heads = ("记录时间","对话","模型","输入","其中缓存","输出","其中推理","总量","耗时","首个 Token","轮次状态","类别")
    base_widths = (175,225,240,85,88,82,88,91,90,95,102,110)
    column_anchors = {
        "ts": "w", "title": "w", "model": "w",
        "input": "e", "cached": "e", "output": "e", "reasoning": "e", "total": "e",
        "duration": "e", "first": "e", "usage_status": "w", "family": "w",
    }
    tree = ttk.Treeview(box, columns=cols, show="headings", height=5)
    for tone,(foreground,background) in _TABLE_TONES.items():
        tree.tag_configure("usage-"+tone,foreground=foreground,background=background)
    register_scroll_area(options, tree, enabled=tree.winfo_ismapped)
    exact_values = {}
    identities = {}
    scale = max(1,float(tree.winfo_fpixels("1i"))/96)
    layout_kind = None
    inspector=tk.Label(page,bg="#202c38",fg="#dce6ed",font=typefont("caption"),
                       anchor="w",justify="left",padx=9,pady=4)

    def show_selected_model(_event=None):
        selected=tree.selection()
        fields=dict(identities.get(selected[0],())) if selected else {}
        model=fields.get("完整模型 ID")
        if not model:
            inspector.pack_forget()
            return
        inspector.configure(text="完整模型 ID   "+model,
                            wraplength=max(100,page.winfo_width()-42))
        if not inspector.winfo_manager():
            inspector.pack(side="bottom",fill="x",padx=12,pady=(0,6),before=box)

    tree.bind("<<TreeviewSelect>>",show_selected_model,add="+")
    page.bind("<Configure>",show_selected_model,add="+")

    def show_exact_tokens(event):
        if getattr(event,"keysym","")=="Return":
            iid=tree.focus() or next(iter(tree.selection()),"")
        else:
            if tree.identify_region(event.x,event.y)!="cell":
                return
            iid=tree.identify_row(event.y)
        details=exact_values.get(iid)
        if details is not None:
            fields=[f"{label}  {value}" for label,value in identities.get(iid,()) if value]
            fields.extend(f"{label}  {value:,}" if value is not None else f"{label}  —"
                          for label,value in details.items())
            messagebox.showinfo("用量明细", "\n".join(fields), parent=page)
        return "break"
    tree.bind("<Double-1>", show_exact_tokens)
    tree.bind("<Return>", show_exact_tokens)

    def layout(kind):
        nonlocal layout_kind
        if layout_kind == kind:
            return
        layout_kind = kind
        order = ("title","model","total","input","cached","output","reasoning")
        names,anchors,widths = dict(zip(cols,heads)),dict(column_anchors),dict(zip(cols,base_widths))
        flexible = {"title"}
        minima = {"title":185,"model":60}
        if kind == "model":
            # Keep identity/classification and headline total in the first columns.
            order = ("title","family","model","total","input","cached","output","reasoning")
            names["title"]="模型 ID"
            widths.update(title=280,family=96)
            minima["title"]=215
        elif kind == "raw":
            order = ("ts","usage_status","title","model","total","input","cached","output","reasoning","duration","first")
            flexible.add("model")
            minima["model"]=202
        elif kind == "hour":
            order = cols[:8]
            names.update(zip(order,("本地时间","五小时剩余","每周剩余","采样数","轮次数","总 Token","平均耗时","平均首字")))
            anchors.update({c:"e" for c in order[1:]})
            widths.update(ts=170,title=118,model=104)
            minima.update(title=96,model=86)
            flexible={"ts"}
        elif kind == "recovery":
            order=("title","input")
            names.update(title="最近状态",input="续作次数")
            widths.update(title=318,input=110)
        else:
            names["title"]=mode.get()
        if kind in ("model","thread","role","day"):
            names["model"], anchors["model"], widths["model"]="轮次","e",60
        tree.configure(displaycolumns=order)
        for col in order:
            anchor=anchors[col]
            tree.heading(col,text=names[col],anchor=anchor)
            tree.column(col,width=round(widths[col]*scale),minwidth=round(minima.get(col,66)*scale),
                        anchor=anchor,stretch=col in flexible)

    def put(iid,values,index,tone=None):
        tree.insert("","end",iid=iid,values=values,
                    tags=("usage-"+(tone or ("stripe" if index%2 else "plain")),))
    ybar = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
    xbar = ttk.Scrollbar(box, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ybar.grid(row=0, column=1, sticky="ns")
    xbar.grid(row=1, column=0, sticky="ew")
    box.rowconfigure(0, weight=1)
    box.columnconfigure(0, weight=1)
    chart=tk.Canvas(page,background="#1b2230",height=145,highlightthickness=0)

    previous=None
    def refresh():
        nonlocal previous
        running,message=store.backfill.status()
        load.configure(text="停止补录" if running else "补录本时段")
        progress.set(message or ("正在补录…" if running else ""))
        if progress.get() and not notice.winfo_manager():
            notice.pack(side="right",padx=6,fill="x",expand=True)
        elif not progress.get():
            notice.pack_forget()
        kind=views[mode.get()]
        since,until=usage_date_bounds(span.get())
        with store.lock:
            version=store.db.total_changes
        key=(version,since,until,kind,chart.winfo_width(),chart.winfo_height())
        if previous==key:
            return
        same_view=previous is not None and previous[1:4]==key[1:4]
        old_scroll=(tree.xview()[0],tree.yview()[0]) if same_view else (0.0,0.0)
        old_selection=set(tree.selection()) if same_view else set()
        old_focus=tree.focus() if same_view else ""
        def restore_view():
            # Record/geometry refresh must not reset where the user is reading.
            tree.xview_moveto(old_scroll[0])
            tree.yview_moveto(old_scroll[1])
            keep=[iid for iid in old_selection if tree.exists(iid)]
            if keep:
                tree.selection_set(*keep)
            if old_focus and tree.exists(old_focus):
                tree.focus(old_focus)
            show_selected_model()
        previous=key
        account=store.get("account")
        rows=_filter_date_bounds(store.workspace_usage(since,account=account),since,until) if kind not in ("limits","recovery") else []
        history=_filter_date_bounds(store.history(since,account=account),since,until) if kind in ("limits","hour") else []
        stats=store.recoveries(since,account=account) if kind=="recovery" else {}
        if kind in ("limits","tokens"):
            exact_values.clear()
            identities.clear()
            show_selected_model()
            box.pack_forget()
            chart.pack(fill="both",expand=True)
            if kind=="limits":
                series=[(format_ts(h["ts"],"%m-%d %H:%M"),100-h["five"],100-h["week"]) for h in history]
                latest=max(history,key=lambda h:h["ts"]) if history else None
                metrics(("采样点",len(history)),("五小时剩余",f"{100-latest['five']:g}%" if latest else "—"),
                        ("每周剩余",f"{100-latest['week']:g}%" if latest else "—"),("起始采样",format_ts(history[0]["ts"],"%m-%d %H:%M") if history else "—"))
                summary.set("余额走势 · 本机采样" if history else "本时段暂无额度快照")
                status.set("剩余百分比随重置而回升，离线时段无采样。")
            else:
                series=[(r["label"],r["total"],r["cached"]) for r in reversed(summarize(rows,"day"))]
                metrics(("总 Token",compact(sum(p[1] for p in series)) if series else "—"),
                        ("缓存输入",compact(sum(p[2] for p in series)) if series else "—"),("有用量记录的轮次",len(rows)),("记录天数",len(series)))
                summary.set("每日用量 · 总量与缓存输入" if series else "本时段暂无用量记录，可切换范围或补录")
                status.set("只显示有可靠用量的日期，空白时段不按零消耗计算。")
            if len(series)>450:
                series=[series[round(i*(len(series)-1)/449)] for i in range(450)]
            draw(chart,series,kind=="limits")
            return
        chart.pack_forget()
        if not box.winfo_manager():
            box.pack(fill="both",expand=True,padx=12,pady=(0,6))
        tree.delete(*tree.get_children())
        exact_values.clear()
        identities.clear()
        layout(kind)
        if kind=="hour":
            groups=hours(rows,history)
            metrics(("总 Token",compact(sum(r["total"] for r in rows)) if rows else "—"),("记录小时",len(groups)),("有用量记录的轮次",len(rows)),("额度采样",len(history)))
            summary.set("逐小时明细 · 本地时间" if groups else "本时段暂无小时记录，可切换范围或补录")
            status.set("额度为全账户在该小时内首末样本的剩余量。双击行可查看精确 Token 数。")
            for index,r in enumerate(groups):
                iid=f"hour_{r['label']}"
                stamp=localize_dated_text(r["label"])
                put(iid,(stamp,r["five"],r["week"],r["samples"],r["count"],
                    compact(r["total"]) if r["count"] else "—",elapsed(r["duration_ms"]),elapsed(r["first_ms"])),index)
                identities[iid]=(("本地时间",stamp),)
                exact_values[iid] = {"总 Token": r["total"] if r["count"] else None}
            restore_view()
            return
        if kind=="recovery":
            total=sum(stats.values())
            started=total-stats.get("提交未确认",0)-stats.get("发送前阻断",0)
            rate=f"{started/total:.1%}" if total else "暂无数据"
            metrics(("启动确认率",rate if total else "—"),("确认启动",started),("续作记录",total),("轮次结束",stats.get("轮次结束",0)))
            summary.set("续作状态分布" if total else "本时段暂无续作记录")
            status.set("只统计原会话续作提交。轮次结束不代表原任务已经验收。")
            for index,(name,n) in enumerate(stats.items()):
                put("outcome_"+name,("",name,"",n),index,_RECOVERY_TONE.get(name))
            restore_view()
            return
        keys = ("input", "cached", "output", "reasoning", "total")
        sums = {k: sum(int(r.get(k) or 0) for r in rows) for k in keys}
        fmt = compact
        metrics(("总 Token",fmt(sums["total"]) if rows else "—"),("其中缓存输入",fmt(sums["cached"]) if rows else "—"),
                ("输出 Token",fmt(sums["output"]) if rows else "—"),("有用量记录的轮次",len(rows)))
        if rows:
            subject="按模型类别着色" if kind=="model" else mode.get()
            info="完整 ID 和精确值" if kind in ("model","raw") else "精确值"
            summary.set(f"{subject} · 双击数据行或按 Enter 查看{info}")
        else:
            summary.set("本时段暂无可核对的用量记录，可切换范围或补录")
        status.set("含失败或中断时已经记录的 Token；缓存属于输入，推理属于输出，不重复计算。空白表示暂无记录，可点击「补录本时段」。")
        if kind!="raw":
            labels={}
            for index,r in enumerate(summarize(rows,kind)):
                label=r["label"]
                labels[label]=labels.get(label,0)+1
                iid=f"summary_{labels[label]}:{label}"
                family,tone=_model_group(label) if kind=="model" else ("",_ROLE_TONE.get(label) if kind=="role" else None)
                put(iid,("",label,r["count"],*(fmt(r[k]) for k in keys),"","","",family),index,tone)
                identities[iid]=(("完整模型 ID",label),("类别",family)) if kind=="model" else ((mode.get(),label),)
                exact_values[iid] = {label: r[key] for key,label in zip(
                    keys,("输入 Token","缓存 Token","输出 Token","推理 Token","总 Token"))}
            restore_view()
            return
        for index,r in enumerate(rows):
            try:
                stamp = format_ts(float(r["ts"]),"%m-%d %H:%M:%S") if r.get("ts") is not None else "—"
            except (ValueError, TypeError, OSError, OverflowError):
                stamp = "—"
            iid=f"turn_{r.get('turn') or index}"
            title,model,state=r.get("title",""),r.get("model",""),usage_status_label(r)
            put(iid,(stamp,title,model,*(fmt(int(r.get(k) or 0)) for k in keys),
                elapsed(r.get("duration_ms")),elapsed(r.get("first_ms")),state),index,
                _TURN_TONE.get(r.get("usage_status")))
            identities[iid]=(("对话",title),("完整模型 ID",model),("轮次状态",state))
            exact_values[iid] = {label: int(r.get(key) or 0) for key,label in zip(
                keys,("输入 Token","缓存 Token","输出 Token","推理 Token","总 Token"))}
        restore_view()

    for var in (mode,span):
        var.trace_add("write",lambda *_:refresh())
    return refresh
