"""Navigation, palette and the compact queue preview. No background I/O."""
import tkinter as tk
from tkinter import ttk
from datetime import datetime
from .clock_ui import format_dt
from .task_clock import clock_config, start_label
from . import __version__
from .typography import FONT, LABEL_INK, PRIMARY_INK, SECONDARY_INK, TIME_INK, font

BG, PANEL, LINE = "#0e1114", "#181c20", "#2a3137"
RAIL = "#14191d"
INK, SOFT, BLUE, GREEN, GOLD = PRIMARY_INK, SECONDARY_INK, "#78adff", "#62d5a4", "#efb86b"



def theme(root, scale):
    style=ttk.Style(root)
    style.theme_use("clam")
    root.configure(bg=BG)
    for option,value in (("*Text.background","#12171b"),("*Text.foreground",INK),
                         ("*Text.insertBackground",BLUE),("*Text.selectBackground","#31516c"),
                         ("*Text.selectForeground","#ffffff"),("*Listbox.background",PANEL),
                         ("*Listbox.foreground",INK),("*Listbox.selectBackground","#31516c"),
                         ("*Listbox.selectForeground","#ffffff"),("*Menu.background",PANEL),
                         ("*Menu.foreground",INK),("*Menu.activeBackground","#2a353d"),
                         ("*Menu.activeForeground",INK),("*Menu.borderWidth",0),
                         ("*Toplevel.background",PANEL)):
        root.option_add(option,value)
    style.configure(".",font=(FONT,10),background=PANEL,foreground=INK,
                    bordercolor=LINE,darkcolor=LINE,lightcolor=LINE,focuscolor=BLUE,
                    fieldbackground="#12171b",arrowcolor=SOFT,insertcolor=INK,
                    selectforeground="#ffffff",selectbackground="#31516c")
    style.map(".",foreground=[("disabled","#7d8991")])
    from .ui_style import buttons
    buttons(style,scale,INK,BLUE)
    for item in ("TCheckbutton","TRadiobutton"):
        style.configure(item,background=PANEL,foreground=INK,
                        indicatorbackground=BG,indicatorforeground=BG,indicatormargin=5)
        style.map(item,background=[("active",PANEL)],
                  foreground=[("disabled",SOFT),("selected",GREEN)],
                  indicatorbackground=[("selected",GREEN),("active",SOFT)])
    height=max(16,round(17*scale))
    def switch_image(enabled,track):
        width=2*height+round(9*scale)
        img=tk.PhotoImage(master=root,width=width,height=height)
        r=height/2
        for y in range(height):
            edge=round(r-max(0,r*r-(y+.5-r)**2)**.5)
            img.put(track,to=(edge,y,height*2-edge,y+1))
            thumb=(r-2)**2-(y+.5-r)**2
            if thumb>0:
                mid=r+height*enabled
                img.put("#f5f8fa",to=(round(mid-thumb**.5),y,round(mid+thumb**.5),y+1))
        return img
    off,on,disabled=root.switch_images=(switch_image(0,"#46525b"),
                                        switch_image(1,"#168b6d"),
                                        switch_image(0,"#343d43"))
    style.element_create("Switch.indicator","image",off,("disabled",disabled),
                         ("selected",on),sticky="w")
    style.layout("Switch.TCheckbutton",[("Checkbutton.padding",{"sticky":"nsew","children":[
        ("Switch.indicator",{"side":"left","sticky":"w"}),
        ("Checkbutton.focus",{"side":"left","sticky":"w","children":[
            ("Checkbutton.label",{"sticky":"w"})]})]})])
    style.configure("Switch.TCheckbutton",background=PANEL,foreground=INK,padding=(2,3))
    style.map("Switch.TCheckbutton",foreground=[("disabled",SOFT),("selected",GREEN),
                                                ("!selected",INK)],
              background=[("active",PANEL)])
    for item in ("TCombobox","TEntry","TSpinbox"):
        style.configure(item,padding=6,fieldbackground="#12171b",background="#20272c",
                        foreground=INK,bordercolor=LINE,arrowcolor=SOFT)
        style.map(item,fieldbackground=[("readonly","#12171b"),("focus","#151b1f")],
                  foreground=[("readonly",INK),("disabled",SOFT)],
                  background=[("active","#2a343b"),("readonly","#20272c")],
                  bordercolor=[("focus",BLUE)])
    style.configure("TNotebook",background=BG,bordercolor=LINE,lightcolor=LINE,
                    darkcolor=LINE,borderwidth=0,tabmargins=(0,0,0,7))
    style.configure("TNotebook.Tab",padding=(15,9),background="#182127",foreground="#b4c4d0",
                    focuscolor="#638fb7",bordercolor="#273844",lightcolor="#273844",
                    darkcolor="#273844",borderwidth=1)
    style.map("TNotebook.Tab",background=[("selected","#253c51"),("active","#23323f")],
              foreground=[("selected","#e2f0ff"),("active",INK)],
              bordercolor=[("selected","#496c8e"),("active","#3e586c")],
              lightcolor=[("selected","#496c8e")],darkcolor=[("selected","#496c8e")],
              expand=[("selected",(0,0,0,0))])
    style.configure("Treeview",font=font("table"),rowheight=int(36*scale),borderwidth=0,
                    background=PANEL,fieldbackground=PANEL,foreground=INK,relief="flat")
    style.configure("Treeview.Heading",font=font("label"),background="#1c2630",
                    foreground=LABEL_INK,padding=(8,8),relief="flat",borderwidth=0)
    style.map("Treeview.Heading",background=[("active","#252f35")],
              foreground=[("active",INK)])
    style.map("Treeview",background=[("selected","#294b6b")],
              foreground=[("selected","#f4f7fa")])
    style.configure("TScrollbar",background="#252d32",troughcolor=BG,borderwidth=0,arrowsize=12)
    style.map("TScrollbar",background=[("active","#4b5b65")])
    style.configure("TSeparator",background=LINE)
    for name,tint in (("Five",BLUE),("Week",GREEN),("Low",GOLD)):
        style.configure(name+".Horizontal.TProgressbar",background=tint,troughcolor=LINE,
                        borderwidth=0,lightcolor=tint,darkcolor=tint,thickness=8)


class Navigation:
    SELECTED_BG = "#202c35"
    HOVER_BG = "#1d262c"

    def __init__(self,root,scale,wake):
        self.active=None
        self.hovered=None
        self.items={}
        self.titles={}
        self.indicators={}
        self.icons={}
        self.scale=scale
        self.groups={}
        self.on_change=lambda:None
        self._notified_selection=None
        self._presented=None
        self._present_token=None
        self._accent_token=None
        # Tk timers are interpreter-wide, but Python registers the callable
        # on the widget invoking after(). Keep these on the toplevel that
        # cancels pending work at shutdown (rather than on a child frame).
        self._clock=root.winfo_toplevel()
        self._button_appearance={}
        rail=tk.Frame(root,bg=RAIL,padx=10,pady=11)
        rail.pack(side="left",fill="y")
        tk.Label(rail,text="CCC",font=(FONT,20,"bold"),fg=BLUE,bg=RAIL).pack(anchor="w",padx=9)
        tk.Label(rail,text=__version__,font=font("caption"),fg=SOFT,bg=RAIL).pack(anchor="w",padx=9,pady=(0,16))
        self.rail=rail
        body=tk.Frame(root,bg=BG,padx=20,pady=16)
        body.pack(fill="both",expand=True)
        top=tk.Frame(body,bg=BG)
        top.pack(fill="x",pady=(0,16))
        self.heading=tk.Label(top,bg=BG,fg=INK,font=font("title"))
        refresh=ttk.Button(top,text="刷新额度",style="Quiet.TButton",command=lambda:wake(True))
        self.health=tk.Label(top,bg=BG,fg=SOFT,font=(FONT,10),anchor="w",justify="left")
        top.columnconfigure(1,weight=1)
        self.heading.grid(row=0,column=0,sticky="w")
        refresh.grid(row=0,column=2,sticky="e")
        self.health.grid(row=0,column=1,sticky="e",padx=12)
        import tkinter.font as tkfont
        health_font=tkfont.Font(root=root,font=self.health.cget("font"))
        layout_state=[None,None]
        def arrange_header():
            layout_state[0]=None
            width=max(1,top.winfo_width())
            req=self.heading.winfo_reqwidth()+refresh.winfo_reqwidth()+24
            compact=health_font.measure(self.health.cget("text"))+req>width
            target_wrap=width if compact else 0
            if layout_state[1]==(compact,target_wrap):
                return
            layout_state[1]=(compact,target_wrap)
            self.health.configure(wraplength=target_wrap)
            if compact:
                self.health.grid_configure(row=1,column=0,columnspan=3,sticky="ew",padx=0,pady=(3,0))
            else:
                self.health.grid_configure(row=0,column=1,columnspan=1,sticky="e",padx=12,pady=0)
        def schedule_header(_event=None):
            if layout_state[0] is None:
                layout_state[0]=root.after_idle(arrange_header)
        for widget in (top,self.heading,self.health):
            widget.bind("<Configure>",schedule_header,add="+")
        self.host=tk.Frame(body,bg=BG)
        self.host.pack(fill="both",expand=True)
        self.host.bind("<Destroy>",self._stop_present,add="+")

    def page(self,title,group=False):
        f=ttk.Notebook(self.host) if group else tk.Frame(self.host,bg=BG)
        from .ui_style import SHORT,icon
        sections={"概览":"总览","任务中心":"管理","更多工具":"工具与设置"}
        if title in sections:
            tk.Label(self.rail,text=sections[title],bg=RAIL,fg=LABEL_INK,anchor="w",
                     font=font("label")).pack(fill="x",padx=8,pady=(7,2))
        row=tk.Frame(self.rail,bg=RAIL)
        row.pack(fill="x",pady=2)
        marker=tk.Frame(row,bg=RAIL,width=3)
        marker.pack(side="left",fill="y",padx=(0,4),pady=3)
        self.indicators[f]=marker
        self.titles[f]=title
        self.icons[f]={color:icon(row,title,color,self.scale) for color in (BLUE,INK,SOFT)}
        b=tk.Button(row,text=SHORT.get(title,title),image=self.icons[f][SOFT],compound="left",
                    anchor="w",padx=8,pady=8,bd=0,
                    fg=SOFT,bg=RAIL,activebackground=RAIL,activeforeground=SOFT,
                    cursor="hand2",font=(FONT,10,"bold"),relief="flat",highlightthickness=1,
                    highlightbackground=RAIL,highlightcolor=BLUE,takefocus=True,command=lambda:self.select(f))
        b.ccc_view_title=title
        b.pack(side="left",fill="both",expand=True,ipadx=3)
        b.bind("<Enter>",lambda _event,target=f:self._hover(target,True))
        b.bind("<Leave>",lambda _event,target=f:self._hover(target,False))
        b.bind("<Return>",lambda _event:(b.invoke(),"break")[1])
        self.items[f]=b
        if group:
            f.bind("<<NotebookTabChanged>>",lambda e:self._tab_changed(f))
        return f

    def subpage(self,group,title):
        page=tk.Frame(group,bg=PANEL,padx=14,pady=12)
        group.add(page,text=title)
        self.groups[page]=group
        return page

    def _hover(self,page,entered):
        if page not in self.items:
            return
        if entered:
            self.hovered=page
        elif self.hovered is page:
            self.hovered=None
        self._refresh_buttons()

    def _refresh_buttons(self):
        for page,button in self.items.items():
            if page is self.active:
                bg,fg=self.SELECTED_BG,BLUE
            elif page is self.hovered:
                bg,fg=self.HOVER_BG,INK
            else:
                bg,fg=RAIL,SOFT
            appearance=(bg,fg,page is self.active)
            if self._button_appearance.get(page)==appearance:
                continue
            self._button_appearance[page]=appearance
            button.configure(bg=bg,fg=fg,image=self.icons[page][fg],activebackground=bg,
                             activeforeground=fg,highlightbackground=bg)
            self.indicators[page].configure(bg=BLUE if page is self.active else RAIL)

    def select(self,page=None):
        if page is None:
            return self.active.select() if isinstance(self.active,ttk.Notebook) else str(self.active)
        selected=self.groups.get(page,page)
        if self.active is not selected:
            self.active=selected
            self._refresh_buttons()
            self.heading.configure(text=self.titles[selected])
        if selected is not page:
            selected.select(page)
        self._schedule_present()

    def _stop_present(self,event):
        if event.widget is self.host:
            self._cancel_accent()
            if self._present_token is not None:
                self._clock.after_cancel(self._present_token)
                self._present_token=None

    def _cancel_accent(self):
        if self._accent_token is not None:
            self._clock.after_cancel(self._accent_token)
            self._accent_token=None

    def _accent_in(self, page):
        """Light up only the selected rail marker. Never move or blend a page."""
        self._cancel_accent()
        from .ui_style import motion_allowed
        if not motion_allowed(self.host) or not self.host.winfo_viewable():
            return
        shades=("#36516b","#506e91","#688ebc",BLUE)
        def frame(i):
            self._accent_token=None
            if self.active is not page:
                return
            self.indicators[page].configure(bg=shades[i])
            if i+1<len(shades):
                self._accent_token=self._clock.after(24,lambda:frame(i+1))
        frame(0)

    def _schedule_present(self):
        if self._notified_selection==self.select() and self._presented is self.active:
            return
        if self._present_token is None:
            self._present_token=self._clock.after_idle(self._present)

    def _present(self):
        self._present_token=None
        chosen=self.active
        current=self.select()
        if chosen is not self._presented:
            old=self._presented
            # Page geometry always fills a stable host; it must not force
            # all surrounding columns to remeasure on a route change.
            chosen.place(x=0,y=0,relwidth=1,relheight=1)
            chosen.tkraise()
            if old is not None:
                old.place_forget()
            self._presented=chosen
            if old is not None:
                self._accent_in(chosen)
        if current!=self._notified_selection:
            self._notified_selection=current
            self.on_change()

    def _tab_changed(self,group):
        if self.active is group:
            self._schedule_present()

def preview(home,store,open_tasks,task_action=None):
    from .appointment import title_preview,model_label
    from .task_display import TASK_TONES, task_badge, task_tone
    panel=tk.Frame(home,bg=PANEL,padx=17,pady=12)
    panel.pack(fill="both",expand=True)
    line=tk.Frame(panel,bg=PANEL)
    line.pack(fill="x")
    tk.Label(line,text="当前任务",bg=PANEL,fg=INK,font=font("section")).pack(side="left")
    ttk.Button(line,text="查看全部  ›",command=open_tasks).pack(side="right")
    rows=tk.Frame(panel,bg=PANEL)
    rows.pack(fill="both",expand=True,pady=(8,0))
    last=None
    selected=[None]
    menu=tk.Menu(panel,tearoff=False)
    if task_action:
        for op,label in (("cancel","取消执行…"),("remove","移出列表…")):
            menu.add_command(label=label,command=lambda k=op:task_action(selected[0],k) if selected[0] else None)
        menu.add_command(label="打开任务中心",command=open_tasks)
    def refresh():
        nonlocal last
        all_rows=store.current_jobs(display=True)
        cfg=clock_config(store)
        by_id={j["id"]:j for j in all_rows}
        def timing(j):
            if j["state"]=="wait":
                if store.excluded(j):return "已排除自动续作"
                if reason:=store.hold_reason(j,by_id):return reason
            return start_label(j,cfg)
        jobs=[j for j in all_rows if j["state"] in ("wait","pause","running","sending","check")]
        jobs.sort(key=lambda j:("running","sending","check","wait","pause").index(j["state"]))
        snapshot=[(j["id"],j["state"],title_preview(j),model_label(j),timing(j),
                   task_badge(j),task_tone(j)) for j in jobs[:4]]
        if last==snapshot:
            return
        last=snapshot
        for widget in rows.winfo_children():
            widget.destroy()
        if not jobs:
            tk.Label(rows,bg=PANEL,fg=SOFT,font=(FONT,10),text="暂无待处理任务").pack(expand=True)
        for index,(jid,state,title,model,when,caption,tone) in enumerate(snapshot):
            line=tk.Frame(rows,bg=PANEL,pady=5)
            line.pack(fill="x")
            _group,_symbol,fg,bg=TASK_TONES[tone]
            badge=tk.Label(line,bg=bg,fg=fg,text=caption,font=font("label"),padx=8,pady=3)
            badge.is_task_badge=True
            badge.pack(side="left",padx=(0,10))
            meta=tk.Label(line,bg=PANEL,fg=SOFT,text=model,font=font("caption"))
            meta.pack(side="right",padx=(10,0))
            body=tk.Frame(line,bg=PANEL)
            body.pack(side="left",fill="x",expand=True)
            name=tk.Label(body,bg=PANEL,fg=INK,text=title.replace(chr(10)," ")[:44],
                          font=font("body"),anchor="w")
            name.pack(fill="x")
            labels=[badge,meta,body,name]
            if when:
                hint=tk.Label(body,bg=PANEL,fg=TIME_INK,text=when,font=font("caption"),anchor="w")
                hint.pack(fill="x")
                labels.append(hint)
            def context(event,job_id=jid,row=line):
                if not task_action:return
                selected[0]=job_id
                for widget in rows.winfo_children():
                    if isinstance(widget,tk.Frame):
                        widget.configure(bg="#294b6b" if widget is row else PANEL)
                        for child in widget.winfo_children():
                            if isinstance(child,tk.Label) and not getattr(child,"is_task_badge",False):
                                child.configure(bg="#294b6b" if widget is row else PANEL)
                menu.tk_popup(event.x_root,event.y_root)
                return "break"
            line.bind("<Button-3>",context)
            for widget in labels:widget.bind("<Button-3>",context)
            if index < len(snapshot)-1:
                tk.Frame(rows,bg=LINE,height=1).pack(fill="x",padx=1)
    return refresh
