"""Local Tk dashboard. All I/O beyond the queue runs on the engine thread."""
from datetime import datetime
from .clock_ui import format_ts
from .run_log_ui import RunLog, log_level
import re
from pathlib import Path
from time import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from .store import DEFAULT, STATES
from .task_clock import clock_config, start_label
from .task_display import EXTERNAL_HANDOFF_LABEL, task_columns, task_state_label, resume_explanation
from . import appointment
from .dialog_position import show_centered

from .dashboard import BG, INK, SOFT as MUTED, PANEL, LINE, BLUE, GREEN, GOLD, FONT
def stamp(t, *, seconds=True):
    return format_ts(t,"%m-%d %H:%M:%S" if seconds else "%m-%d %H:%M") if t else "待确认"
def countdown(t):
    if not t:
        return "等待数据"
    sec=max(0,int(t-time()+.99))
    h,r=divmod(sec,3600)
    return f"{h:02}:{r//60:02}:{r%60:02}"
def _main_window_size(work,scale):
    # Tk's screen geometry includes the taskbar and can describe the wrong
    # monitor. Keep the normal chrome visible even at a high display scale.
    l,t,r,b=work
    w=max(1,r-l)
    h=max(1,b-t)
    width=max(1,min(round(1310*scale),w-max(24,round(36*scale))))
    height=max(1,min(round(850*scale),h-max(40,round(48*scale))))
    return width,height

def label(parent,text,size=10,color=INK,bold=False,bg=PANEL,**kw):
    return tk.Label(parent,text=text,bg=bg,fg=color,font=(FONT,max(10,size),"bold" if bold else "normal"),anchor="w",**kw)
def box(parent,**kw):
    return tk.Frame(parent,bg=PANEL,**kw)
def button(parent,text,cmd,primary=False,*,style=None):
    return ttk.Button(parent,text=text,command=cmd,style=style or ("Primary.TButton" if primary else "TButton"))


def _toolbar_rows(requested_widths, available_width):
    """Greedily wrap controls without dropping any item or shrinking its request width."""
    limit=max(1,int(available_width))
    rows=[]
    row=[]
    used=0
    for index,requested in enumerate(requested_widths):
        width=max(1,int(requested))
        if row and used+width>limit:
            rows.append(tuple(row))
            row=[]
            used=0
        row.append(index)
        used+=width
    if row:
        rows.append(tuple(row))
    return tuple(rows)


def _responsive_toolbar(container, controls):
    """Place (widget, horizontal_padding, expands) controls in measured rows."""
    state={"rows":None,"scheduled":False,"masters":[]}
    def reflow():
        state["scheduled"]=False
        if not container.winfo_exists():
            return
        try:
            inset=sum(container.winfo_pixels(container.cget(option))*2
                      for option in ("padx","borderwidth","highlightthickness"))
        except (tk.TclError,ValueError):
            inset=0
        available=max(1,container.winfo_width()-inset)
        widths=[widget.winfo_reqwidth()+container.winfo_pixels(pad[0])+container.winfo_pixels(pad[1])
                for widget,pad,_expand in controls]
        rows=_toolbar_rows(widths,available)
        if rows==state["rows"]:
            return
        for widget,_pad,_expand in controls:
            widget.grid_forget()
        # Use independent row geometry masters. A single Tk grid shares column
        # widths across rows, so disjoint column numbers made wrapped rows start
        # after all earlier rows instead of starting again at the left edge.
        masters=state["masters"]
        while len(masters)<len(rows):
            masters.append(box(container))
        for row_index,master in enumerate(masters):
            if row_index>=len(rows):
                master.pack_forget()
                continue
            master.pack(fill="x",anchor="w")
            for position,(_,_,expand) in enumerate(controls):
                master.grid_columnconfigure(position,weight=0)
            for position,index in enumerate(rows[row_index]):
                widget,pad,expand=controls[index]
                widget.grid(in_=master,row=0,column=position,sticky="ew" if expand else "w",
                            padx=pad,pady=(0,6))
                # The grid master is a younger sibling, not the widget's Tk parent.
                # Without restoring stacking order it paints over the control on Windows.
                widget.tkraise()
                if expand:
                    master.grid_columnconfigure(position,weight=1)
        state["rows"]=rows
    def schedule(_event=None):
        if not state["scheduled"] and container.winfo_exists():
            state["scheduled"]=True
            container.after_idle(reflow)
    container.bind("<Configure>",schedule,add="+")
    for widget,_pad,_expand in controls:
        widget.bind("<Configure>",schedule,add="+")
    schedule()
def build(root,store,wake,autostart_get,autostart_set,quit_app,tip_callback=None,*,radar=None,updater=None,update_notice=""):
    from .overview import opening_wait_caption, summary
    from .hover_help import HoverHelp
    from .wheel_guard import install as install_wheel_guard, register_scroll_area
    from .scroll_viewport import FrameViewport
    install_wheel_guard(root)
    root.configure(bg=BG)
    help_by_path={}
    def help_for(key):
        try:
            from .help_text import help_text
            return help_text(key)
        except (ImportError, AttributeError, KeyError):
            return ""
    def explain(widget,key,include_children=False):
        path=str(widget)
        previous=help_by_path.get(path)
        if previous is not None and previous.widget is widget:
            return previous
        if previous is not None:
            previous.close()
        controller=HoverHelp(widget,lambda k=key:help_for(k),delay_ms=550,
                             include_children=include_children,root=root)
        help_by_path[path]=controller
        return controller
    def dismiss_help():
        for controller in tuple(help_by_path.values()):
            controller.dismiss()
    scale=max(1,root.winfo_fpixels("1i")/96)
    from .dialog_position import monitor_work_area
    width,height=_main_window_size(monitor_work_area(root),scale)
    root.geometry(f"{width}x{height}")
    root.minsize(min(width,int(1030*scale)),min(height,int(650*scale)))
    from . import dashboard, cards_ui, windows_ui, opening_usage_ui
    from .workspace_ui import HistoryScope
    dashboard.theme(root,scale)
    tabs=dashboard.Navigation(root,scale,wake)
    health=tabs.health
    main=tabs.page("概览")
    sessions=tabs.page("用量统计")
    opening=tabs.page("自动开启用量")
    windows=tabs.page("额度历史")
    radar_page=tabs.page("重置雷达") if radar is not None else None
    ladder_page=tabs.page("模型天梯")
    radar_panel=None
    radar_signature=None
    tasks=tabs.page("任务中心")
    logs=tabs.page("运行记录")
    more=tabs.page("更多工具",True)
    settings_group=tabs.page("设置",True)
    usage,projects,contexts,following=[tabs.subpage(more,n) for n in ("统计与导出","项目","上下文","跟踪")]
    settings_page,template,wrap=[tabs.subpage(settings_group,n) for n in ("常规","继续原会话的提示词","低额度收尾提醒")]
    from . import release_update_ui
    release_update_ui.build(tabs.subpage(settings_group,"关于与更新"),updater=updater,update_notice=update_notice)
    settings_view=tk.Canvas(settings_page,bg=PANEL,highlightthickness=0,bd=0)
    settings_scroll=ttk.Scrollbar(settings_page,orient="vertical",command=settings_view.yview)
    settings_page.rowconfigure(0,weight=1)
    settings_page.columnconfigure(0,weight=1)
    settings_view.grid(row=0,column=0,sticky="nsew")
    settings=box(settings_view)
    FrameViewport(settings_view,settings,settings_scroll)
    register_scroll_area(settings_page,settings_view)
    def settings_wheel(event):
        widget=event.widget
        while widget is not None:
            if widget is settings_page:
                settings_page._ccc_selector_wheel_route(event)
                return "break"
            widget=getattr(widget,"master",None)
    for seq in ("<MouseWheel>","<Button-4>","<Button-5>"):
        root.bind(seq,settings_wheel,add="+")
    def settings_focus(event):
        widget=event.widget
        if widget is settings or not isinstance(widget,tk.Widget):
            return
        ancestor=widget.master
        while ancestor is not None and ancestor is not settings:
            ancestor=getattr(ancestor,"master",None)
        if ancestor is not settings or not widget.winfo_ismapped():
            return
        viewport_height=settings_view.winfo_height()
        total=settings.winfo_height()
        if total<=viewport_height:
            return
        top=widget.winfo_rooty()-settings.winfo_rooty()
        visible=settings_view.canvasy(0)
        bottom=top+widget.winfo_height()
        if top<visible:
            settings_view.yview_moveto(max(0,top-4)/total)
        elif bottom>visible+viewport_height:
            settings_view.yview_moveto((bottom-viewport_height+4)/total)
    root.bind("<FocusIn>",settings_focus,add="+")
    tabs.select(main)
    cards=tk.Frame(main,bg=BG)
    cards.pack(fill="x",pady=(0,8))
    gauges=[]
    for i,name in enumerate(("五小时额度","每周额度")):
        cards.columnconfigure(i,weight=1,uniform="card")
        card=box(cards,padx=18,pady=13,highlightbackground=LINE,highlightcolor=LINE,highlightthickness=1)
        card.grid(row=0,column=i,sticky="nsew",padx=(0,6) if i==0 else (6,0))
        line=box(card)
        line.pack(fill="x")
        label(line,name,11,INK,True).pack(side="left")
        number=label(line,"—",19,BLUE if not i else GREEN,True)
        number.pack(side="right")
        meter=ttk.Progressbar(card,maximum=100)
        meter.pack(fill="x",pady=8)
        detail=label(card,"正在读取",10,INK,True)
        detail.pack(fill="x")
        explain(card,"five" if i==0 else "week",include_children=True)
        gauges.append((number,meter,detail))
    from .workspace_strip import OtherWorkspaces
    other_spaces=OtherWorkspaces(main,store,after_widget=cards)
    usage_entry=box(main,padx=15,pady=9,highlightbackground=LINE,highlightcolor=LINE,highlightthickness=1)
    usage_entry.pack(fill="x",pady=(8,0))
    explain(usage_entry,"usage",include_children=True)
    label(usage_entry,"用量统计",11,INK,True).pack(side="left")
    label(usage_entry,"查看每日 Token、模型消耗和完整轮次明细",9,MUTED).pack(side="left",padx=12)
    button(usage_entry,"打开用量统计  ›",lambda:tabs.select(sessions),True).pack(side="right")
    controls=box(main,padx=15,pady=12,highlightbackground=LINE,highlightcolor=LINE,highlightthickness=1)
    controls.pack(fill="x",pady=(13,0))
    actions=box(main,padx=16,pady=11,highlightbackground=LINE,highlightcolor=LINE,highlightthickness=1)
    actions.pack(fill="x",pady=(1,13))
    toggles={}
    def toggle(k):
        val=toggles[k].get()
        if val and k=="recovery" and not messagebox.askokcancel("额度恢复后继续原会话",
            "开关跟随同一用户在 Codex 中选择的工作区。只在原工作区额度恢复后按原权限续作，包括完全访问。请避免其他工具重复恢复。",parent=root):
            toggles[k].set(False)
            return
        if val and k=="timer" and not messagebox.askokcancel("空闲时自动开启五小时窗口",
            "跟随同一用户在 Codex 中选择的工作区。确认五小时窗口空闲后会发送一次低消耗真实请求。不同工作区分别计时。",parent=root):
            toggles[k].set(False)
            return
        store.set(**{k:val})
        wake(True)
    network=tk.BooleanVar(root,store.get("network"))
    def change_network():
        if network.get() and not messagebox.askokcancel("网络中断后续作",
            "需先开启「额度恢复后继续原会话」。网络、服务或限流错误后会发送续接词。中断前已执行的操作可能重复，请将敏感任务加入排除名单。",parent=root):
            network.set(False)
            return
        store.set(network=network.get())
        wake(True)
    for col in (0,1):
        controls.columnconfigure(col,weight=1,uniform="options")
    toggles["network"]=network
    labels=(("timer","空闲时自动开启五小时窗口"),("queue","自动执行已预约的对话"),
            ("recovery","额度恢复后继续原会话"),("network","网络或服务中断后重试原会话"),
            ("wrap_enabled","五小时剩余 5% 时提醒收尾"))
    switches={}
    for i,(key,name) in enumerate(labels):
        if key!="network":
            toggles[key]=tk.BooleanVar(root,store.get(key))
        action=change_network if key=="network" else lambda k=key:toggle(k)
        widget=ttk.Checkbutton(controls,text=name,variable=toggles[key],command=action,style="Switch.TCheckbutton")
        widget.grid(row=i//2,column=i%2,sticky="w",padx=6,pady=5)
        switches[key]=widget
        key_help={"timer":"timer","queue":"schedule","recovery":"resume",
                  "network":"network","wrap_enabled":"wrap"}[key]
        explain(widget,key_help)
    def network_status(*_):
        ready=toggles["recovery"].get()
        switches["network"].configure(text="网络或服务中断后重试原会话" if ready else "网络重试（需先开启额度恢复续作）")
        for checkbox in (switches["network"],network_settings):
            checkbox.state(["!disabled"] if ready or network.get() else ["disabled"])
    wrap_link=button(controls,"设置收尾比例和提示词  ›",lambda:tabs.select(wrap))
    explain(wrap_link,"wrap_settings")
    wrap_link.grid(row=2,column=1,sticky="w",padx=6,pady=4)
    toggles["paused"]=tk.BooleanVar(root,store.get("paused"))
    pause_switch=ttk.Checkbutton(actions,text="暂停全部调度",variable=toggles["paused"],command=lambda:toggle("paused"))
    pause_switch.pack(side="left")
    explain(pause_switch,"pause")
    def pause_for(minutes=None):
        if minutes is None:
            minutes=simpledialog.askinteger("定时暂停","暂停调度多少分钟？可输入 1 到 1440。\n已发送的轮次会继续运行。到点后按原开关恢复。",initialvalue=30,minvalue=1,maxvalue=1440,parent=root)
        if minutes:
            store.pause_until(int(time()+minutes*60+.999))
            toggles["paused"].set(True)
            wake()
    timed_pause=button(actions,"定时暂停",pause_for)
    timed_pause.pack(side="left",padx=4)
    explain(timed_pause,"timed_pause")
    reserve_new=button(actions,"＋ 预约新对话",lambda:edit(None),True)
    reserve_new.pack(side="right")
    explain(reserve_new,"new")
    refresh_home=dashboard.preview(main,store,lambda:tabs.select(tasks),
        lambda jid,op:dashboard_task_action(jid,op))
    def refresh_home_with_help():
        refresh_home()
        for widget in main.winfo_children():
            for child in HoverHelp._descendants(widget):
                try:
                    if child.cget("text")==STATES["check"]:
                        explain(child,"check")
                except (tk.TclError,AttributeError):
                    pass
    refresh_windows=HistoryScope(windows,store).build(windows,windows_ui.build)
    opening_scope=HistoryScope(opening,store)
    refresh_opening=None
    refresh_cards=cards_ui.build(
        sessions,store,
        open_quota=lambda:tabs.select(windows),
        open_export=lambda:tabs.select(usage),
    )
    from .closing_ui import build as build_wrap
    build_wrap(wrap,store,wake,toggles["wrap_enabled"],lambda:toggle("wrap_enabled"))
    from . import schedule_fields,usage_ui,follow_ui
    refresh_follow=follow_ui.build(following,store,wake)
    from tkinter import simpledialog
    refresh_usage=usage_ui.build(usage,store,wake)
    def notice(msg):
        messagebox.showinfo("CCC",msg,parent=root)
    def edit(row,copy=False,initial_text="",project_cwd="",project_folder=None):
        if copy:
            if row["kind"]!="new":
                return notice("续作词不能作为独立任务复制。请从原始预约复制。")
            row=dict(row,id=None,title=(row["title"]+" · 副本") if row["title"] else "",state="wait",thread_id="",due=0)
        if row and row['state'] not in ('wait','pause'):
            notice("仅可编辑等待中或已暂停的任务")
            return
        form_account=store.get("account")
        if not form_account or store.get("profile_user") and store.get("quota").get("account")!=form_account:
            notice("等待首次获取账户信息后即可预约，额度为零也能保存。")
            wake(True)
            return
        d=tk.Toplevel(root,bg=PANEL,padx=20,pady=15)
        d.withdraw()
        d.title("编辑任务" if row else "预约新对话")
        d.transient(root)
        d.minsize(390,430)
        d.grid_rowconfigure(0,weight=1)
        d.grid_columnconfigure(0,weight=1)
        viewport=tk.Canvas(d,bg=PANEL,highlightthickness=0,bd=0)
        scrollbar=ttk.Scrollbar(d,orient="vertical",command=viewport.yview)
        viewport.grid(row=0,column=0,sticky="nsew")
        body=tk.Frame(viewport,bg=PANEL,padx=10,pady=7)
        form_view=FrameViewport(viewport,body,scrollbar)
        form_view.bind_wheel(d)
        fields={}
        locked=bool(row and row["thread_id"])
        resume=row and row["kind"]=="resume"
        from .catalog import appointment_recommendation, model_route
        cwd_default=appointment.preferred_directory(project_cwd,store.get("appointment_default_cwd"))
        with store.lock:
            catalog_owner=store.get("catalog_account")
            catalog_matches=bool(catalog_owner and catalog_owner==store.get("account"))
            native_models=dict(store.get("catalog") or {}) if catalog_matches else {}
            web_models=dict(store.get("catalog_web") or {}) if catalog_matches else {}
            catalog_labels=(store.get("catalog_labels") or {}) if catalog_matches else {}
            configured=store.get("catalog_configured") or {}
            preferred=(configured.get("model") if isinstance(configured,dict)
                       and configured.get("cwd")==cwd_default else None)
            recommendation, recommended_effort=appointment_recommendation(
                native_models,preferred if preferred in native_models else store.get("catalog_default"),
                store.get("catalog_at"),time())
            if recommendation and not recommended_effort:
                recommended_effort=native_models[recommendation][0]
        models=native_models | web_models
        if row and not copy:
            recommendation=recommended_effort=""
        content_label=("预约发给原会话的正文" if row and row.get("followup_due") else "本会话续接词 · 留空使用全局模板" if resume else "任务内容")
        label(body,content_label,11,INK,True).pack(fill="x",pady=(0,7))
        content=tk.Text(body,font=(FONT,10),width=46,height=5,wrap="word",relief="solid",borderwidth=1,padx=9,pady=7,undo=True)
        content.pack(fill="both",expand=True,pady=(0,9))
        if row:
            content.insert("1.0",row["prompt"])
        elif initial_text:
            content.insert("1.0",initial_text)

        # Only old records with inherited settings retain that behavior.
        inherit_label="执行时读取设置"
        no_model="请选择模型"
        no_effort="请先选模型"
        inherit_model=bool(row and not copy and not row["model"])
        inherit_effort=bool(row and not copy and not row["effort"])
        choices=tuple(models)
        if locked and row["model"] and row["model"] not in choices:
            choices=(*choices,row["model"])
        model_display={}
        model_lookup={}
        for model in choices:
            display=catalog_labels.get(model) or model
            if model_route(model)=="web":
                display="Web · "+display
            if display in (inherit_label,no_model,no_effort) or display in model_lookup:
                display=f"{display} [{model}]"
            model_display[model]=display
            model_lookup[display]=model
        widgets={}
        def add_field(parent,key,name,default,choices_list=None):
            line=box(parent)
            line.pack(fill="x",pady=3)
            label(line,name,width=10).pack(side="left")
            value=(row[key] or default) if row and key in ("model","effort") else row[key] if row else default
            if key=="model":
                value=model_display.get(value,value)
            var=fields[key]=tk.StringVar(d,value)
            if key=="cwd" and not locked:
                button(line,"选择",lambda:vdir()).pack(side="right",padx=5)
            widget=(ttk.Combobox(line,textvariable=var,values=choices_list,state="readonly")
                    if choices_list is not None else ttk.Entry(line,textvariable=var))
            widget.pack(side="left",fill="x",expand=True)
            widgets[key]=widget
            if locked:
                widget.configure(state="disabled")

        model_settings=box(body)
        model_settings.pack(fill="x",pady=(0,7))
        initial_model=((row["model"] or inherit_label) if row and not copy
                       else (row["model"] if row else "") or recommendation or no_model)
        initial_effort=((row["effort"] or inherit_label) if row and not copy
                        else (row["effort"] if row else "") or recommended_effort or no_effort)
        model_values=(*((inherit_label,) if inherit_model else ()),*model_lookup)
        add_field(model_settings,"model","模型",initial_model,model_values)
        add_field(model_settings,"effort","推理强度",initial_effort,())
        model_notice=label(model_settings,"",9,MUTED,wraplength=460,justify="left")
        model_settings.bind("<Configure>",lambda e:model_notice.configure(wraplength=max(180,e.width-6)))

        advanced=box(body)
        advanced_body=box(body)
        reset_trigger=((row["reset_window"],int(row["reset_anchor"]),row["reset_observed"])
                       if row and not locked and not copy and row.get("reset_window") else None)
        options=schedule_fields.build(body,(row["due"] if reset_trigger else (row["anchor"] or row["due"]))
                                      if row and not locked and not copy else 0,
            row["priority"] if row else 1,
            row["folder"] if row else (current_folder() if project_folder is None else project_folder),
            store,advanced_parent=advanced_body,reset_trigger=reset_trigger)
        if locked:
            label(body,"已关联会话，保留原有执行时间。",9,MUTED).pack(fill="x")
        else:
            from . import native_sections
            section_line=box(body)
            section_line.pack(fill="x",pady=(6,3))
            label(section_line,"Codex 分区",width=10).pack(side="left")
            section_var=tk.StringVar(d)
            section_picker=ttk.Combobox(section_line,textvariable=section_var,state="readonly")
            section_picker.pack(side="left",fill="x",expand=True)
            section_hint=label(body,"",9,MUTED)
            section_hint.pack(fill="x")
            section_options={}
            initial_section=row.get("section_id","") if row else ""
            previous_sections=None
            def refresh_sections():
                nonlocal section_options,previous_sections
                available=store.native_section_rows()
                if previous_sections!=available or not section_options:
                    saved=section_options.get(section_var.get(),initial_section)
                    section_options=native_sections.choices(available or {},saved)
                    section_picker.configure(values=tuple(section_options))
                    section_var.set(next(k for k,v in section_options.items() if v==saved))
                    section_hint.configure(text=("分区列表暂不可用，可不指定分区。"
                        if available is None else "原生侧栏分区，不改变工作目录或 CCC 分组。"))
                    previous_sections=available
            refresh_sections()
            def poll_sections():
                nonlocal section_poll
                refresh_sections()
                section_poll=root.after(750,poll_sections)
            section_poll=root.after(750,poll_sections)
            def stop_section_poll(event):
                if event.widget is d:
                    try:
                        if section_poll in root.tk.call("after","info"):
                            root.after_cancel(section_poll)
                    except tk.TclError:
                        pass
            d.bind("<Destroy>",stop_section_poll,add="+")
        advanced.pack(fill="x",pady=(9,2))
        advanced_open=tk.BooleanVar(d,False)
        def toggle_advanced(opened=None):
            opened=not advanced_open.get() if opened is None else opened
            advanced_open.set(opened)
            if opened:
                advanced_body.pack(fill="x",pady=2)
            else:
                advanced_body.pack_forget()
            advanced_toggle.configure(text="收起高级选项 ▴" if opened else "高级选项 ▾")
            if d.winfo_viewable():
                show_centered(d,root,(d.winfo_width(),500),scroll=(body,viewport))
                d.update_idletasks()
                form_view.refresh(top=not opened)
        advanced_toggle=ttk.Button(advanced,text="高级选项 ▾",command=toggle_advanced)
        advanced_toggle.pack(anchor="w")

        add_field(advanced_body,"title","对话名称","")
        add_field(advanced_body,"cwd","工作目录",cwd_default)
        def vdir():
            dest=filedialog.askdirectory(parent=d,mustexist=True)
            if dest:
                fields["cwd"].set(dest)
        if not locked:
            def model_changed(event=None):
                model=model_lookup.get(fields["model"].get(),"")
                efforts=models.get(model,())
                keep_inherit=inherit_effort and not event
                widgets["effort"].configure(values=(*((inherit_label,) if keep_inherit else ()),*efforts))
                effort=fields["effort"].get()
                if effort not in efforts and not (keep_inherit and effort==inherit_label):
                    fields["effort"].set(("low" if "low" in efforts else efforts[0]) if efforts else no_effort)
                if model_route(model)=="web":
                    hint="Web 选项来自本机 Codex。独立额度与提交路径未确认时，预约会暂停，不会改用原生模型。"
                elif not choices:
                    hint="暂未读取到本账号的模型，请稍后重新打开预约。"
                elif fields["model"].get()==inherit_label or fields["effort"].get()==inherit_label:
                    hint="旧预约保留原设置；需要固定型号或强度时可手动选择。"
                elif not model:
                    hint="请选择这条预约要使用的具体模型。"
                elif model==recommendation:
                    hint="已预选具体模型和强度，保存后按所选设置执行。"
                else:
                    hint=""
                if hint:
                    model_notice.configure(text=hint)
                    model_notice.pack(fill="x",pady=(2,0))
                else:
                    model_notice.pack_forget()
            widgets["model"].bind("<<ComboboxSelected>>",model_changed)
            widgets["effort"].bind("<<ComboboxSelected>>",lambda _e:model_changed())
            model_changed()
            label(advanced_body,"名称留空，不覆盖 Codex 的名称／首句预览。",9,MUTED,
                  wraplength=480,justify="left").pack(fill="x",pady=(0,5))
        from .deadline_ui import build as deadline_field
        latest=deadline_field(advanced_body,row["deadline"] if row and not copy else 0)
        parents={"无前置任务":0}
        for job in store.current_jobs():
            if not row or job["id"]!=row["id"]:
                parents[f"#{job['id']} · {appointment.title_preview(job)[:28]} · {task_state_label(job['state'],job['note'])}"]=job["id"]
        initial=row["parent_id"] if row and not copy else 0
        selected=tk.StringVar(d,next((k for k,v in parents.items() if v==initial),"无前置任务"))
        chain=box(advanced_body)
        chain.pack(fill="x",pady=3)
        patterns={"仅一次":"","每天":"daily","工作日":"weekdays","每周":"weekly"}
        selected_pattern=tk.StringVar(d,next((k for k,v in patterns.items() if row and not copy and row["pattern"]==v),"仅一次"))
        if not locked:
            ttk.Combobox(chain,textvariable=selected_pattern,values=list(patterns),width=8,state="readonly").pack(side="right")
            from .repeat_limit import build as count_field
            get_count=count_field(chain,selected_pattern,row["remaining"] if row and not copy else 0)
        label(chain,"前置轮次结束后执行").pack(side="left")
        ttk.Combobox(chain,textvariable=selected,values=list(parents),state="readonly").pack(side="left",fill="x",expand=True,padx=8)
        def save():
            if form_account!=store.get("account") or (row and row.get("account",form_account)!=form_account):
                return notice("工作区已切换，请在原工作区重新打开预约。")
            values={k:v.get().strip() for k,v in fields.items()}
            values["model"]=model_lookup.get(values["model"],values["model"])
            if values["model"]==inherit_label and inherit_model:
                values["model"]=""
            if values["effort"]==inherit_label and inherit_effort:
                values["effort"]=""
            if values["model"]==no_model:
                values["model"]=""
            if values["effort"]==no_effort:
                values["effort"]=""
            values["prompt"]=content.get("1.0","end-1c").strip()
            try:
                if not locked:
                    try:
                        values["cwd"]=appointment.directory(values["cwd"])
                    except ValueError:
                        toggle_advanced(True)
                        widgets["cwd"].focus_set()
                        raise
                if not locked and (not row or copy) and (not values["model"] or not values["effort"]):
                    viewport.yview_moveto(0)
                    widgets["model" if not values["model"] else "effort"].focus_set()
                    raise ValueError("请先选择具体模型和推理强度。")
                schedule_values=options()
                values.update(schedule_values)
                values["deadline"]=latest(schedule_values["due"] or int(time()))
                if values["deadline"] and values["deadline"]<=time():
                    raise ValueError("最迟提交时间已过，请选择未来时间或清空。")
                if not locked and values["model"] and (
                        catalog_owner!=store.get("account") or
                        not model_route(values["model"]) or values["model"] not in models or
                        values["effort"] and values["effort"] not in models[values["model"]]):
                    viewport.yview_moveto(0)
                    widgets["model" if values["model"] not in models else "effort"].focus_set()
                    raise ValueError("模型或强度已不可用，请重新选择")
                values["parent_id"]=parents[selected.get()]
                if not locked:
                    values["section_id"]=section_options[section_var.get()]
                    values["pattern"]=patterns[selected_pattern.get()]
                    values["remaining"]=get_count()
                    if values["pattern"] and (not row or copy or values["pattern"]!=row["pattern"]
                                             or values["remaining"]!=row["remaining"]):
                        count=values["remaining"]
                        span=f"含本期共执行 {count} 期。" if count else "未设置期数上限。"
                        if not messagebox.askokcancel("启用周期预约",
                            span+"每期正常结束后才安排下一期，每期创建新对话。前置条件只用于首期。错过多期只执行一项，取消待执行项可停止周期。",parent=d):
                            return
                if row and not copy:
                    store.edit(row["id"],**({k:values[k] for k in ("prompt","group","priority","parent_id","deadline")} if locked else values))
                else:
                    store.add(**values,account=form_account)
            except ValueError as exc:
                messagebox.showerror("无法保存",str(exc),parent=d)
                return
            d.destroy()
            tabs.select(tasks)
            wake()
        footer=tk.Frame(d,bg=PANEL,padx=12,pady=9,highlightbackground=LINE,highlightthickness=1)
        footer.grid(row=1,column=0,columnspan=2,sticky="ew")
        button(footer,"保存任务" if row else "保存预约",save,True).pack(side="right")
        button(footer,"取消",d.destroy,style="Quiet.TButton").pack(side="right",padx=(0,8))
        d.bind("<Escape>",lambda _e:d.destroy())
        show_centered(d,root,(660,500),scroll=(body,viewport))
        d.update_idletasks()
        form_view.refresh(top=True)
        d.grab_set()
        content.focus_set()
    from .task_display import (TASK_FILTERS, TaskFilters, configure_task_tree, task_badge,
                               task_kind, task_matches, task_tone)
    # Put the actionable statuses at the top, not beyond the model/notes columns.
    quick_states=box(tasks)
    quick_states.pack(fill="x",pady=(0,4))
    status_var=tk.StringVar(root,value="全部")
    task_filters=TaskFilters(quick_states,status_var,_responsive_toolbar)
    bar=box(tasks)
    bar.pack(fill="x",pady=(0,8))
    def act(op,ids_override=None):
        selected_ids=list(map(int,ids_override)) if ids_override is not None else list(map(int,tree.selection()))
        if not selected_ids:
            return notice("请先选择任务")
        ids=selected_ids
        if op in ("group","rank"):
            val=simpledialog.askstring("批量调整","输入分组名称，留空移出分组" if op=="group" else "输入优先级（高、普通、低）",parent=root)
            if val is None:return
            val=val.strip()
            if op=="rank" and val not in ("高","普通","低"):
                return notice("请输入高、普通或低")
            with store.lock,store.db:
                if op=="group":
                    store.db.executemany("update jobs set folder=? where id=?",[(val,i) for i in ids])
                else:
                    store.db.executemany("update jobs set priority=? where id=?",[(("高","普通","低").index(val),i) for i in ids])
            refresh_tasks()
            wake()
            return
        if op=="remove" and len(ids)>1:
            return notice("移出列表请一次选择一个任务。")
        if len(ids)>1:
            if op not in ("pause","wait","cancel"):
                return notice("请只选择一个任务")
            if not messagebox.askyesno("批量操作",f"对选中的 {len(ids)} 项执行此操作？需核对的任务不会批量重发。",parent=root):return
            with store.lock:
                selected=[j for j in store.current_jobs() if j["id"] in ids and j["state"] in ("wait","pause")]
                count=sum(bool(store.action(j["id"],op)) for j in selected)
            refresh_tasks()
            wake()
            return notice(f"已处理 {count} 项，跳过 {len(ids)-count} 项")
        jid=ids[0]
        row=next((j for j in store.current_jobs() if j["id"]==jid),None)
        if not row:
            return
        if op=="reserve_here":
            if row["account"]!=store.get("account"):
                return notice("此目录来自其他账户的任务，未用于新预约。")
            try:
                cwd=appointment.directory(row["cwd"])
            except ValueError as exc:
                return notice(str(exc))
            return edit(None,project_cwd=cwd,project_folder=row["folder"])
        if op=="copy":
            return edit(row,True)
        if op=="edit":
            return edit(row)
        pending=store.receipt_status(jid) if row["state"]=="check" else None
        if op=="details":
            end=stamp(row["deadline"]) if row["deadline"] else "不限"
            summary=f"会话  {row['thread_id'] or '待创建'}\n目录  {row['cwd']}\n模型  {appointment.model_label(row)} · {row['effort'] or '默认强度'}\n最迟提交  {end}\n{row['note']}"
            history=store.timeline(jid)
            if history and len(history)<100 and history[-1]["state"]==STATES["wait"] and not history[-1]["note"]:
                summary+=f"\n登记时间  {stamp(history[-1]['ts'])}"
            explanation=resume_explanation(row["note"])
            if explanation:
                summary+="\n\n"+explanation
            if row["pattern"]:
                summary+="\n"+(f"剩余 {row['remaining']} 期（含本期）" if row["remaining"] else "未限制期数")
            from .timeline_ui import show
            info=None
            def recheck():
                if store.request_receipt(jid,pending["nonce"]):
                    wake()
                else:
                    notice("任务状态已变化，请重新查看。")
            paused=store.get("paused")
            if pending:
                when=stamp(pending["retry_at"]) if pending["retry_at"]>time() else "等待后台检查"
                info=f"已复核 {pending['tries']} 次，下次 {when}。尚未确认是否送达，不会自动重发。"
                if paused:
                    info+="调度暂停期间不检查回执。"
            approve=None
            parent=row["review_parent"]
            if parent:
                before=next((r for r in store.current_jobs() if r["id"]==parent),None)
                if before:
                    summary+=f"\n前一步  #{parent} {appointment.title_preview(before)} · {task_state_label(before['state'],before['note'])}\n前一步会话  {before['thread_id'] or '待创建'}"
                info="前一步正常结束后，重新打开详情即可确认。"
                if before and before["state"]=="done":
                    info="请先在 Codex 中核对前一步成果，再决定是否继续。"
                    def approve():
                        if not messagebox.askyesno("确认前一步成果",
                                f"确认任务 #{parent} 的成果符合要求，允许任务 #{jid} 在调度条件满足时执行吗？",
                                default="no",parent=root):
                            return False
                        if not store.approve_step(jid,parent):
                            notice("状态已变化，请重新核对。")
                        wake()
                        return True
            return show(root,store,jid,summary,row["sent"],info,recheck if pending and not paused else None,approve,thread_id=row["thread_id"])
        if op=="cancel" and not messagebox.askyesno("取消任务","取消后不再自动提交这一项，如为周期任务也将停止后续预约。不会删除原 Codex 对话。",parent=root):
            return
        if op=="remove":
            action_text=("仅从 CCC 列表隐藏这条已取消的任务。" if row["state"]=="cancel"
                         else "将取消任务并从 CCC 列表隐藏。")
            if not messagebox.askyesno("移出任务列表",
                    action_text+"保留 CCC 历史记录，不删除原 Codex 对话。有关联依赖或未核清回执的任务不能移出。",
                    parent=root):
                return
        if op=="wait" and row["state"]=="check":
            if pending or row.get("submission")=="unknown":
                return notice("提交结果尚未确认，不能重新排队。请通过“详情”安排只读回执复核。")
            if row.get("submission")!="not_sent":
                return notice("旧记录缺少可核实的发送状态，不能重新排队。请先在 Codex 核对原会话。")
            if not messagebox.askyesno("确认重新排队",
                "该任务原文未发送。请先确认原会话仍停在同一轮中断、原权限未变，再重新排队。",
                default="no",parent=root):
                return
        changed=store.remove_task(jid) if op=="remove" else store.action(jid,op)
        if not changed:
            if op=="remove":
                return notice("未移出：任务状态、账户、回执或依赖关系不满足安全条件。")
            return notice("当前状态不支持此操作，或已到排序边界。")
        refresh_tasks()
        wake()
    def dashboard_task_action(jid,op):
        act(op,[str(jid)])
    reserve_button=button(bar,"＋ 预约新对话",lambda:edit(None),True)
    toolbar_controls=[(reserve_button,(0,10),False)]
    for op,n in (("details","详情"),("edit","编辑"),("pause","暂停"),("wait","重新排队")):
        widget=button(bar,n,lambda op=op:act(op))
        toolbar_controls.append((widget,(0,6),False))
    widget=button(bar,"取消执行",lambda:act("cancel"),style="Danger.TButton")
    toolbar_controls.append((widget,(0,6),False))
    widget=button(bar,"移出列表…",lambda:act("remove"),style="Danger.TButton")
    toolbar_controls.append((widget,(0,6),False))
    menu=ttk.Menubutton(bar,text="更多操作")
    options=tk.Menu(menu,tearoff=False)
    menu.configure(menu=options)
    for op,n in (("copy","复制"),("up","上移"),("down","下移"),("group","分组"),("rank","优先级"),("cancel","取消任务"),("remove","移出列表…")):
        options.add_command(label=n,command=lambda k=op:act(k))
    toolbar_controls.append((menu,(0,6),False))
    filters=box(tasks)
    filters.pack(fill="x",pady=(0,8))
    filter_controls=[]
    search_label=label(filters,"搜索",9,MUTED)
    filter_controls.append((search_label,(0,6),False))
    search_var=tk.StringVar(root)
    search_entry=ttk.Entry(filters,textvariable=search_var)
    filter_controls.append((search_entry,(0,8),True))
    status_combo=ttk.Combobox(filters,textvariable=status_var,state="readonly",width=12,
        values=tuple(dict.fromkeys((*TASK_FILTERS,*STATES.values(),EXTERNAL_HANDOFF_LABEL))))
    filter_controls.append((status_combo,(0,6),False))
    folder_var=tk.StringVar(root,value="全部分组")
    def current_folder():
        return folder_var.get()[4:] if folder_var.get().startswith("组 · ") else ""
    def go_folder(name):
        search_var.set("")
        status_var.set("全部")
        folder_var.set("组 · "+name if name else "未分组")
        tabs.select(tasks)
    from .projects_ui import build as project_page
    refresh_projects=project_page(projects,store,go_folder)
    def handoff(context=None):
        name=current_folder() if context is None else "会话 "+context["thread_id"]
        if not name:return notice("请先选择一个有名称的项目分组。")
        win=tk.Toplevel(root,bg=PANEL,padx=16,pady=14)
        win.withdraw()
        win.transient(root)
        win.title("项目交接 · "+name)
        label(win,"记录目标、已完成事项、待办和关键文件。仅保存在本机。").pack(fill="x")
        txt=tk.Text(win,font=(FONT,10),width=60,height=12,wrap="word",undo=True)
        txt.pack(fill="both",expand=True,pady=8)
        seed="" if context is None else (
            f"原会话 {context['title']}\n会话 ID {context['thread_id']}\n"
            "目标与授权范围\n\n已完成及验证结果\n\n关键文件和位置\n\n未完成事项\n")
        txt.insert("1.0",store.get("handoffs").get(name,seed))
        def save_note(draft=False):
            notes=store.get("handoffs")
            value=txt.get("1.0","end-1c").strip()
            if value:notes[name]=value
            else:notes.pop(name,None)
            store.set(handoffs=notes)
            win.destroy()
            if draft and value:edit(None,initial_text=value)
        footer=tk.Frame(win,bg=PANEL)
        footer.pack(side="bottom",before=txt,fill="x")
        button(footer,"保存交接",save_note,True).pack(side="right")
        button(footer,"保存并填入新预约",lambda:save_note(True)).pack(side="left")
        show_centered(win,root)
        win.grab_set()
    handoff_button=button(filters,"项目交接",handoff)
    from .context_ui import build as context_page
    refresh_context=context_page(contexts,store,handoff)
    folders=ttk.Combobox(filters,textvariable=folder_var,state="readonly",width=13)
    filter_controls.append((folders,(5,0),False))
    clear_button=button(filters,"清除筛选",lambda:(search_var.set(""),status_var.set("全部"),folder_var.set("全部分组")),style="Quiet.TButton")
    filter_controls.append((clear_button,(0,0),False))
    filter_controls.append((handoff_button,(5,0),False))
    _responsive_toolbar(filters,filter_controls)
    def rules():
        from .rules_ui import open_rules
        ids=tree.selection()
        row=next((j for j in store.current_jobs() if str(j["id"]) in ids),None)
        open_rules(root,store,wake,row)
    restore_button=button(bar,"选择要恢复的会话",rules)
    toolbar_controls.append((restore_button,(0,0),False))
    def book_original():
        from .original_appointment_ui import show
        def saved(job_id):
            search_var.set("")
            status_var.set("\u5168\u90e8")
            folder_var.set("\u5168\u90e8\u5206\u7ec4")
            tabs.select(tasks)
            refresh_tasks()
            iid=str(job_id)
            if tree.exists(iid):
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)
            wake()
        show(root,store,saved)
    toolbar_controls.append((button(bar,"\u9884\u7ea6\u5df2\u6709\u4f1a\u8bdd",book_original),(5,0),False))
    _responsive_toolbar(bar,toolbar_controls)
    footer=box(tasks)
    footer.pack(side="bottom",fill="x",pady=(7,0))
    counts=label(footer,"",9,INK,True)
    counts.pack(side="left")
    task_status=label(footer,"",9,MUTED)
    task_status.pack(side="right")
    tree=ttk.Treeview(tasks,columns=("kind","rank","folder","title","model","state","note"),show="headings",selectmode="extended",height=5)
    configure_task_tree(tree)
    register_scroll_area(filters,tree)
    for k,n,size,min_size,stretch in task_columns(scale):
        tree.heading(k,text=n,anchor="w")
        tree.column(k,width=size,minwidth=min_size,stretch=stretch,anchor="w")
    scroll=ttk.Scrollbar(tasks,orient="vertical",command=tree.yview)
    xscroll=ttk.Scrollbar(tasks,orient="horizontal",command=tree.xview)
    tree.configure(yscrollcommand=scroll.set,xscrollcommand=xscroll.set)
    scroll.pack(side="right",fill="y")
    xscroll.pack(side="bottom",fill="x")
    tree.pack(fill="both",expand=True)
    def open_task_row(event=None):
        if event is not None and event.type==tk.EventType.ButtonPress:
            iid=tree.identify_row(event.y)
            if iid:
                tree.selection_set(iid)
                tree.focus(iid)
                act("details",[iid])
        elif len(tree.selection())==1:
            act("details")
        return "break"
    tree.bind("<Double-Button-1>",open_task_row)
    tree.bind("<Return>",open_task_row)
    task_empty=label(tree,"暂无任务，可点击「预约新对话」。",10,MUTED,bg=PANEL)
    def task_selection_changed(_event=None):
        n=len(tree.get_children())
        selected=len(tree.selection())
        task_status.configure(text=f"显示 {n} 项"+(f" · 已选 {selected} 项" if selected else " · Ctrl / Shift 多选"))
    tree.bind("<<TreeviewSelect>>",task_selection_changed)
    task_menu=tk.Menu(tree,tearoff=False)
    for op,n in (("details","详情"),("edit","编辑"),("reserve_here","在此目录预约新对话"),
                 ("pause","暂停"),("wait","重新排队"),("cancel","取消执行…"),("remove","移出列表…")):
        task_menu.add_command(label=n,command=lambda k=op:act(k))
    def task_context(event):
        iid=tree.identify_row(event.y)
        if not iid:
            selected=tree.selection()
            if selected:tree.selection_remove(*selected)
            return "break"
        tree.selection_set(iid)
        tree.focus(iid)
        task_menu.tk_popup(event.x_root,event.y_root)
        return "break"
    tree.bind("<Button-3>",task_context)
    label(template,"自动继续原会话时发送的提示词 · 单独设置的内容优先",11,INK,True).pack(fill="x")
    tools=box(template)
    tools.pack(side="bottom",fill="x",pady=6)
    editor=tk.Text(template,wrap="word",font=(FONT,11),height=5,bd=1,relief="solid",padx=10,pady=10,undo=True)
    editor.pack(fill="both",expand=True,pady=7)
    editor.insert("1.0",store.get("template"))
    def save_template(reset=False):
        value=DEFAULT if reset else editor.get("1.0","end-1c").strip() or DEFAULT
        store.set(template=value)
        editor.delete("1.0","end")
        editor.insert("1.0",value)
        notice("续接词已保存")
    button(tools,"保存",save_template,True).pack(side="left")
    button(tools,"恢复默认",lambda:save_template(True)).pack(side="left",padx=7)
    run_log=RunLog(logs)
    startup=tk.BooleanVar(root,autostart_get())
    def start_change():
        try:
            autostart_set(startup.get())
        except Exception as exc:
            startup.set(autostart_get())
            notice(str(exc))
    ttk.Checkbutton(settings,text="登录 Windows 后在托盘启动",variable=startup,command=start_change).pack(anchor="w",pady=8)
    label(settings,"关闭主窗口后保留在托盘。退出程序后停止调度。\n仅处理本机当前账户的原生 Codex 额度。任务内容保存在本机。",10,MUTED,justify="left").pack(fill="x",pady=12)
    project_path=box(settings)
    project_path.pack(fill="x",pady=(0,7))
    default_path_text=tk.StringVar(root)
    def refresh_default_path():
        current=store.get("appointment_default_cwd")
        default_path_text.set("预约默认目录 · "+(current or "文档 / Codex"))
    def choose_default_path(clear=False):
        if clear:
            store.set(appointment_default_cwd="")
        else:
            dest=filedialog.askdirectory(parent=root,mustexist=True,title="选择新预约的默认本机目录")
            if not dest:
                return
            try:
                store.set(appointment_default_cwd=appointment.directory(dest))
            except ValueError as exc:
                return notice(str(exc))
        refresh_default_path()
    tk.Label(project_path,bg=PANEL,fg=MUTED,textvariable=default_path_text,anchor="w",
             wraplength=340,justify="left").pack(fill="x")
    button(project_path,"选择默认目录",choose_default_path).pack(side="left")
    button(project_path,"恢复默认",lambda:choose_default_path(True)).pack(side="left",padx=6)
    refresh_default_path()
    retry_bar=box(settings)
    retry_bar.pack(fill="x",pady=5)
    def retry_label():
        value=store.get("retry_limit")
        return f"重试上限 · {value} 次" if value else "重试上限 · 不限"
    def configure_limit():
        from .retry_policy import limit
        answer=simpledialog.askstring("设置自动重试上限",
            "单个任务的网络中断和提交前错误合计允许重试多少次？\n输入 1–20，0 表示不限。等待额度不占次数。\n达到上限后暂停，手动重新排队会清零计数。",
            initialvalue=str(store.get("retry_limit")),parent=root)
        if answer is not None:
            try:
                store.set(retry_limit=limit(answer))
            except ValueError as exc:
                return notice(str(exc))
            retry_button.configure(text=retry_label())
            wake()
    retry_button=button(retry_bar,retry_label(),configure_limit)
    network_settings=ttk.Checkbutton(retry_bar,text="网络中断后重试（需开启额度恢复续作）",variable=network,command=change_network)
    _responsive_toolbar(retry_bar,[(network_settings,(0,8),False),(retry_button,(0,0),False)])
    toggles["recovery"].trace_add("write",network_status)
    network.trace_add("write",network_status)
    network_status()
    def reserves():
        from .reserve import parse
        win=tk.Toplevel(root,bg=PANEL,padx=16,pady=12)
        win.withdraw()
        win.title("模型额度预留")
        win.transient(root)
        label(win,"每行填写模型、五小时保留百分比、每周保留百分比。",10,INK,True).pack(fill="x")
        label(win,"例如 gpt-6.3-astra 15 10  或  * 5 5。精确模型规则优先。",9,MUTED).pack(fill="x")
        label(win,"剩余额度达到下限后暂停该模型的新预约和续作。留空关闭。",9,MUTED).pack(fill="x")
        area=tk.Text(win,height=8,width=60,font=(FONT,10))
        area.pack(fill="both",expand=True,pady=8)
        area.insert("1.0","\n".join(f"{m} {v[0]} {v[1]}" for m,v in store.get("reserves").items()))
        def apply():
            try:
                store.set(reserves=parse(area.get("1.0","end")))
            except ValueError as exc:
                messagebox.showerror("规则需要修改",str(exc),parent=win)
                return
            wake(True)
            win.destroy()
        buttons=tk.Frame(win,bg=PANEL)
        buttons.pack(side="bottom",before=area,fill="x")
        button(buttons,"保存规则",apply,True).pack(side="right")
        button(buttons,"取消",win.destroy).pack(side="right",padx=8)
        win.bind("<Escape>",lambda _event:win.destroy())
        show_centered(win,root)
    group_controls=box(settings)
    group_controls.pack(fill="x")
    settings_actions=[button(group_controls,"选择要恢复的会话",rules),
                      button(group_controls,"设置模型保留额度",reserves)]
    def backup():
        from .backup import snapshot
        dest=filedialog.asksaveasfilename(parent=root,title="备份本地任务、设置和统计（包含提示词）",
            initialfile=datetime.now().strftime("CCC-%Y%m%d-%H%M%S.sqlite3"),
            defaultextension=".sqlite3",filetypes=[("SQLite 备份","*.sqlite3")])
        if not dest:return
        try:
            snapshot(store.path,dest)
        except FileExistsError:
            return notice("备份不会覆盖已有文件。请选择新的文件名。")
        except Exception as exc:
            return notice("未完成备份 · "+type(exc).__name__)
        notice("备份已校验，包含本机已保存的 Token 与额度历史、设置和任务提示词。请妥善保管。\n"+dest)
    settings_actions.append(button(group_controls,"备份任务与设置",backup))
    def restore_drafts():
        from .restore_ui import open_restore
        open_restore(root,store,wake)
    settings_actions.append(button(group_controls,"恢复预约草稿",restore_drafts))
    _responsive_toolbar(group_controls,[(widget,(0,8),False) for widget in settings_actions])
    avoid=tk.BooleanVar(root,store.get("avoid_busy"))
    ttk.Checkbutton(settings,text="同目录检测到其他活跃会话时延后提交（近 30 分钟，非文件锁）",
        variable=avoid,command=lambda:(store.set(avoid_busy=avoid.get()),wake())).pack(anchor="w",pady=3)
    alerts=tk.BooleanVar(root,store.get("notifications"))
    ttk.Checkbutton(settings,text="轮次结束或异常时显示托盘通知",variable=alerts,command=lambda:store.set(notifications=alerts.get())).pack(anchor="w",pady=5)
    status_window=None
    def show_status():
        nonlocal status_window
        from . import status_report,status_ui
        if status_window is not None and status_window.winfo_exists():
            status_window.deiconify()
            status_window.lift()
            return
        status_window=status_ui.show(root,lambda:status_report.render(store))
    users=tk.BooleanVar(root,store.get("collect_users"))
    ttk.Checkbutton(settings,text="自动补录当前账户的普通会话用量",variable=users,
        command=lambda:(store.set(collect_users=users.get(),users_since=int(time())),wake())).pack(anchor="w",pady=5)
    bottom=box(settings)
    bottom.pack(anchor="w")
    button(bottom,"后台状态",show_status).pack(side="left")
    button(bottom,"退出程序",quit_app,style="Danger.TButton").pack(side="left",padx=10)
    previous=[None,None]
    def refresh_tasks():
        rows=store.current_jobs(display=True)
        cfg=clock_config(store)
        clock_now=time()
        timings={r["id"]:start_label(r,cfg,now=clock_now) for r in rows}
        query=search_var.get().strip().casefold()
        selected_state=status_var.get()
        view=(rows,query,selected_state,folder_var.get(),store.get("skip_models"),store.get("skip_threads"),
              store.get("only_listed"),store.get("allow_threads"),store.get("retry_limit"),
              store.get("network"),store.get("recovery"),store.get("queue"),store.get("paused"),
              store.get("reserves"),store.get("last_probe"),timings)
        if view==previous[0]:
            return
        previous[0]=view
        by_id={row["id"]:row for row in rows}
        names=["全部分组","未分组"]+sorted({"组 · "+j["folder"] for j in rows if j["folder"]})
        folders.configure(values=names)
        if folder_var.get() not in names:folder_var.set("全部分组")
        scoped=[]
        for j in rows:
            if folder_var.get() not in ("全部分组",("组 · "+j["folder"]) if j["folder"] else "未分组"):
                continue
            state_label=task_state_label(j["state"],j["note"])
            identifiers=" ".join(str(j.get(k,"")) for k in ("conversation_id","session_id","thread_id","conversation","session","chat_id","conversationId","sessionId","threadId"))
            searchable=" ".join((f"#{j['id']}",appointment.title_preview(j),appointment.model_label(j),
                                 state_label,task_kind(j),j["folder"] or "",j["note"] or "",
                                 str(j.get("name","")),identifiers))
            if query and query not in searchable.casefold():
                continue
            scoped.append(j)
        task_filters.update(scoped,selected_state)
        visible=[j for j in scoped if task_matches(j,selected_state)]
        visible_ids={str(j["id"]) for j in visible}
        for iid in tree.get_children():
            if iid not in visible_ids:
                tree.delete(iid)
        for idx,j in enumerate(visible):
            i=str(j["id"])
            note=j["note"]
            if j["state"]=="wait":
                if store.excluded(j):
                    note="已排除自动续作"
                elif j["network"] and not store.get("network"):
                    note="网络重试已关闭"
                elif store.get("paused") or not store.get("recovery" if j["kind"]=="resume" and not j.get("followup_due") else "queue"):
                    note=("已暂停全部调度" if store.get("paused") else
                          "请在概览开启「额度恢复后继续原会话」" if j["kind"]=="resume" and not j.get("followup_due") else "请在概览开启「自动执行已预约的对话」")
                elif reason:=store.hold_reason(j,by_id):
                    note=reason
                else:
                    note=timings[j["id"]] or note or "等待调度检查"
            elif timings[j["id"]]:
                note=timings[j["id"]]+(" · "+note if note else "")
            if j["deadline"] and j["state"] in ("wait","pause"):
                note="最迟 "+stamp(j["deadline"],seconds=False)+" · "+note
            kind=task_kind(j)
            if j["remaining"]:
                note=f"剩 {j['remaining']} 期 · "+note
            vals=(kind,("高","普通","低")[j["priority"]],j["folder"] or "—",f"  #{i} {appointment.title_preview(j)}","  "+appointment.model_label(j),task_badge(j),note)
            tags=("task-"+task_tone(j),)
            if tree.exists(i):
                tree.item(i,values=vals,tags=tags)
                tree.move(i,"",idx)
            else:
                tree.insert("","end",iid=i,values=vals,tags=tags)
        task_selection_changed()
        if visible:
            task_empty.place_forget()
        else:
            task_empty.configure(text="没有符合筛选条件的任务。" if rows else "暂无任务，可点击「预约新对话」。")
            task_empty.place(relx=.5,rely=.46,anchor="center")
    search_var.trace_add("write",lambda *_:refresh_tasks())
    status_var.trace_add("write",lambda *_:refresh_tasks())
    folder_var.trace_add("write",lambda *_:refresh_tasks())
    def quick_menu():
        paused=bool(store.get("paused"))
        until=store.get("pause_until")
        def current():
            return paused==bool(store.get("paused")) and until==store.get("pause_until")
        def switch():
            if current():
                toggles["paused"].set(not paused)
                toggle("paused")
                store.log("已从托盘恢复调度" if paused else "已从托盘暂停调度")
        def indefinite():
            if current():
                store.set(paused=True)
                store.log("已取消定时恢复，保持暂停")
                wake()
        items=[("刷新额度",lambda:wake(True)),("恢复调度" if paused else "暂停全部调度",switch)]
        if not paused:
            items.extend([(f"暂停 {minutes} 分钟",lambda n=minutes:current() and pause_for(n)) for minutes in (30,120)])
        elif until:
            items.append(("改为持续暂停",indefinite))
        items.append(("查看后台状态",show_status))
        return items
    status_key=None
    tip=""
    def update():
        nonlocal status_key,tip
        with store.lock:
            q=store.get("quota")
            diagnostic=dict(getattr(store,"diagnostics",{}))
            desktop=diagnostic.get("codex_desktop")
            quota_unavailable=diagnostic.get("quota_unavailable",False)
            shared_host=diagnostic.get("codex_shared_host",False)
            revision=(store.db.total_changes,desktop,quota_unavailable,shared_host)
        if revision!=status_key:
            paused=store.get("paused")
            toggles["paused"].set(paused)
            current_rows,elsewhere=store.workspace_queue()
            line,tip=summary(current_rows,q,paused)
            if elsewhere:
                line+=f"｜其他工作区 {elsewhere} 项"
            if q.get("account"):
                tip=("CCC｜"+store.workspace_label(q["account"])+"｜"+tip.removeprefix("CCC｜"))[:110]
            until=store.get("pause_until")
            if desktop=="closed":
                tip+=" | Codex 已关闭"
            if paused and until:
                tip+="｜"+stamp(until,seconds=False)+" 恢复"
            counts.configure(text=line)
            status_key=revision
        if tip_callback:
            tip_callback(tip)
            if root.state() in ("withdrawn","iconic"):
                root.after(1000,update)
                return
        state=q.get("reason") or {"idle":"窗口空闲","active":"窗口已开启","blocked":"额度受限","unknown":"待核实"}.get(q.get("state"),"正在读取")
        five_boundary=q.get("five_reset")
        if state=="窗口已开启" and not (type(five_boundary) in (int,float) and five_boundary>time()):
            state="五小时窗口待复查"
        try:
            last=stamp(store.get("last_probe"),seconds=False)
            probe=store.get("next_probe")
            upcoming="复核中" if probe and probe<=time() else countdown(probe)
            until=store.get("pause_until")
            heading=stamp(until,seconds=False)+" 恢复" if until else "调度暂停" if store.get("paused") else state
            connection = "Codex 已关闭  ·  " if desktop=="closed" else ""
            workspace=("当前 "+store.workspace_label(q["account"])+"    " if q.get("account") else "")
            if quota_unavailable:
                live_host="桌面仍在运行  ·  " if shared_host else ""
                problem=diagnostic.get("workspace_error") or "额度暂不可读"
                health.configure(text=f"●  {connection or live_host}{problem}",fg=GOLD)
            else:
                color=GOLD if desktop=="closed" else GREEN if heading==state and state=="窗口已开启" else MUTED
                health.configure(text=f"●  {workspace}{connection}{heading}    更新于 {last}    下次检查 {upcoming}",fg=color)
        except (OSError,OverflowError,TypeError,ValueError):
            health.configure(text=("Codex 已关闭 · " if desktop=="closed" else "")+
                             ("调度暂停" if store.get("paused") else state)+" · 时间待确认")
        for k,(number,meter,detail) in zip(("five","week"),gauges):
            used=q.get(k+"_used")
            reset=q.get(k+"_reset")
            if quota_unavailable or q.get("state")=="unknown" and not q.get("account"):
                used=reset=None
            val=max(0,100-used) if used is not None else 0
            number.configure(text=f"剩余 {val:g}%" if used is not None else "—")
            low=used is not None and val<=store.get("wrap_at")
            number.configure(fg=GOLD if low else BLUE if k=="five" else GREEN)
            meter.configure(value=val,style=("Low" if low else "Five" if k=="five" else "Week")+".Horizontal.TProgressbar")
            try:
                if q.get("account") and q.get("state")=="unknown" and not quota_unavailable:
                    window_line=("窗口待确认 · 暂不提交" if used is not None else "该工作区未返回可核实的额度")
                elif k=="five" and q.get("state") in ("idle","unknown"):
                    window_line=opening_wait_caption(q,store.get("last_anchor"),enabled=store.get("timer"),
                                      paused=store.get("paused"),now=time(),diagnostics=diagnostic)
                elif k=="five" and q.get("state")=="active" and not (type(reset) in (int,float) and reset>time()):
                    window_line="上次读数已到期 · 正在复查"
                else:
                    window_line="重置  "+stamp(reset)+"    ·    "+countdown(reset) if reset else "等待核实额度"
                detail.configure(text=window_line,fg=(GOLD if quota_unavailable else INK if reset and used is not None else MUTED))
            except (OSError,OverflowError,TypeError,ValueError):
                detail.configure(text="重置时间待确认")
        luna_state=diagnostic.get("luna_opening") if store.get("timer") else None
        timer_label=("自动开窗（LUNA 接管）" if luna_state=="running" else
                     "自动开窗（等待 LUNA 核实）" if luna_state in ("unknown","waiting","pipe_busy") else "空闲时自动开启五小时窗口")
        if switches["timer"].cget("text")!=timer_label:
            switches["timer"].configure(text=timer_label)
        switches["wrap_enabled"].configure(text=f"五小时剩余 {store.get('wrap_at')}% 时提醒收尾")
        refresh_page()
        root.after(1000,update)
    # Remember the data snapshot for each page, not just the last visible page.
    page_revisions={}
    cached_pages={str(main),str(opening),str(windows),str(sessions)}
    last_opening_signature=None
    def opening_signature():
        try:
            opening_scope.update()
            rows=opening_scope.openings()
            return opening_scope.key,tuple(tuple(row.get(k) for k in ("ts","reset","model","effort","total","input","cached","output","reasoning","state","turn_status",
                "five_before","five_after","week_before","week_after","five_reset_before","five_reset_after",
                "week_reset_before","week_reset_after","after_at","confirmed_at")) for row in rows)
        except Exception:
            return None
    def refresh_page():
        nonlocal last_opening_signature,refresh_opening,radar_panel,radar_signature
        key=tabs.select()
        if key in cached_pages:
            with store.lock:
                rev=(store.db.total_changes,store.db.execute("PRAGMA data_version").fetchone()[0])
                # Titles and parent relationships are maintained in memory by detection.
                metadata=(store.titles.copy(),store.families.copy()) if key in (str(windows),str(sessions)) else None
            # Time-relative ranges and transient read errors still get periodic updates.
            minute=int(time()//60) if key!=str(main) else None
            revision=(rev,minute,metadata)
            if key==str(main):
                # Check elapsed deadlines even when the datastore hasn't changed.
                # No refresh of the actual quota or scheduler is triggered here.
                other_spaces.update((rev,store.diagnostics.get("workspace_error")),time())
            previous_revision=page_revisions.get(key)
            if revision==previous_revision:
                return
            if key==str(main):
                refresh_home_with_help()
            elif key==str(opening):
                signature=opening_signature()
                if refresh_opening is None:
                    refresh_opening=opening_scope.build(opening,opening_usage_ui.build)
                elif (signature is None or signature!=last_opening_signature
                      or previous_revision is None or minute!=previous_revision[1]):
                    refresh_opening()
                last_opening_signature=signature
            elif key==str(windows):
                refresh_windows()
            elif key==str(sessions):
                refresh_cards()
            page_revisions[key]=revision
            return
        if radar_page is not None and key==str(radar_page):
            if radar_panel is None:
                from .radar_ui import RadarPanel
                radar_panel=RadarPanel(radar_page,on_refresh=lambda:radar.refresh(force=True),
                                       on_notify_changed=radar.set_notify)
                radar_panel.pack(fill="both",expand=True)
            view=radar.view(store.get("account"),store.get("pool"))
            if view!=radar_signature:
                radar_panel.render(view)
                radar_signature=view
        elif key==str(ladder_page):
            if not getattr(ladder_page,"ladder",None):
                from .model_ladder_ui import ModelLadder
                ladder_page.ladder=ModelLadder(ladder_page)
                ladder_page.ladder.pack(fill="both",expand=True)
        elif key==str(tasks):
            refresh_tasks()
        elif key==str(usage):
            refresh_usage()
        elif key==str(projects):
            refresh_projects()
        elif key==str(contexts):
            refresh_context()
        elif key==str(following):
            refresh_follow()
        elif key==str(logs):
            with store.lock:
                desktop=getattr(store,"diagnostics",{}).get("codex_desktop")
            run_log.render(store.events(),desktop)
    tabs.on_change=lambda:(dismiss_help(),refresh_page())
    def attach_overview_header_help():
        for widget in HoverHelp._descendants(root):
            try:
                text=widget.cget("text")
            except (tk.TclError,AttributeError):
                continue
            if text=="刷新额度":
                explain(widget,"refresh")
            elif text=="当前任务":
                explain(widget,"tasks")
            elif widget is health:
                explain(widget,"check")
    attach_overview_header_help()
    update()
    return quick_menu
