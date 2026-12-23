"""Read-only home comparison: a compact view of other workspaces' saved readings."""
import tkinter as tk
from tkinter import ttk

from .clock_ui import format_ts
from .dashboard import BLUE, FONT, GOLD, INK, LINE, PANEL, SOFT


def _clock(value):
    if type(value) not in (float,int) or not 0<value<253402300800:
        return ""
    try:
        return format_ts(value,"%m-%d %H:%M")
    except (TypeError,ValueError,OverflowError,OSError):
        return ""


def describe(record, now):
    """Last-known percentage never advances on the clock. Only its qualifier does."""
    _key,_title,observed,state,used,reset=record
    stamp=_clock(observed)
    if not stamp or observed>now+60:
        return "五小时剩余待确认","采样时间异常 · 待刷新","非实时",True,observed if stamp else None
    sample="非实时 · "+stamp+" 读取"
    if type(used) not in (int,float) or not 0<=used<=100:
        return "五小时剩余未记录","额度待刷新",sample,True,None
    amount=f"五小时上次剩余 {100-used:g}%"
    # The proved-idle RPC window moves with wall time: it is not a fixed deadline.
    # A weekly/credit block can also return that idle-looking five-hour timestamp.
    if state=="idle":
        return amount,"上次未开窗 · 无固定重置时间",sample,False,None
    if state=="blocked" and used==0:
        return amount,"五小时窗口未确认 · 待刷新",sample,True,None
    deadline=_clock(reset)
    if not deadline:
        return amount,"重置时间未记录 · 待刷新",sample,True,None
    if reset<=now:
        return amount,"原定 "+deadline+" · 已到时，待刷新",sample,True,None
    return amount,"预计重置 "+deadline,sample,False,reset


class OtherWorkspaces:
    """One constant-size slot. Selection only changes this view, never the active login."""
    def __init__(self,parent,store,*,after_widget=None):
        self.store=store
        self._after=after_widget
        self.host=tk.Frame(parent,bg=parent.cget("bg"),bd=0)
        self.panel=tk.Frame(self.host,bg=PANEL,highlightbackground=LINE,highlightthickness=1,
                            padx=12,pady=5)
        self.panel.pack(fill="x")
        self.panel.columnconfigure(0,weight=1)
        self.head=tk.Frame(self.panel,bg=PANEL)
        self.head.grid(row=0,column=0,sticky="ew")
        self.head.columnconfigure(0,weight=1)
        self.names=tk.Frame(self.head,bg=PANEL)
        self.names.grid(row=0,column=0,sticky="w")
        def make(p,t,color,bold=False):
            return tk.Label(p,text=t,bg=PANEL,fg=color,font=(FONT,10,"bold" if bold else "normal"),
                            anchor="w",justify="left",borderwidth=0,padx=0,pady=0)
        self.caption=make(self.names,"其他工作区",SOFT)
        self.caption.grid(row=0,column=0,sticky="w",padx=(0,9))
        self.only=make(self.names,"",INK,True)
        self.pick=ttk.Menubutton(self.names,style="Workspace.TMenubutton",takefocus=True)
        ttk.Style(parent).configure("Workspace.TMenubutton",padding=(5,1))
        self.menu=tk.Menu(self.pick,tearoff=False,postcommand=self._fill_menu)
        self.pick.configure(menu=self.menu)
        self.observed=make(self.head,"",SOFT)
        self.data=tk.Frame(self.panel,bg=PANEL)
        self.data.grid(row=1,column=0,sticky="ew",pady=(3,0))
        self.amount=make(self.data,"",BLUE,True)
        self.when=make(self.data,"",INK)
        self.amount.grid(row=0,column=0,sticky="w")
        self.panel.bind("<Configure>",self._reflow)
        self.records=()
        self._selection=None
        self._revision=object()
        self._now=None
        self._due=None
        self._copy=None
        self._menu_key=()

    def update(self,revision,now):
        changed=False
        if revision!=self._revision:
            self._revision=revision
            latest=self.store.other_workspace_readings()
            changed=latest!=self.records
            self.records=latest
        clock_back=self._now is not None and now<self._now
        self._now=now
        if not self.records:
            if changed:
                self.host.pack_forget()
                self._menu_key=()
                self.menu.delete(0,"end")
                self._selection=self._due=self._copy=None
            return
        if changed or clock_back or (self._due is not None and now>=self._due):
            self._render()

    def _choose(self,key):
        self._selection=key
        self._render()

    def _fill_menu(self):
        # Opening this view must be useful without switching through accounts one
        # by one. The next tick still expires only the selected inline reading.
        menu_key=[]
        for entry in self.records:
            amount,when,*_=describe(entry,self._now)
            menu_key.append((entry[0],f"{entry[1]}    {amount.removeprefix('五小时')}    {when}"))
        menu_key=tuple(menu_key)
        if menu_key!=self._menu_key:
            self._menu_key=menu_key
            self.menu.delete(0,"end")
            for key,title in menu_key:
                self.menu.add_command(label=title,command=lambda k=key:self._choose(k))

    def _render(self):
        if not self.records:
            return
        self._fill_menu()
        row=next((r for r in self.records if r[0]==self._selection),self.records[0])
        self._selection,title=row[:2]
        amount,when,seen,attention,self._due=describe(row,self._now)
        copy=(title,len(self.records),amount,when,seen,attention)
        if copy==self._copy:
            return
        self._copy=copy
        if not self.host.winfo_manager():
            placement={"after":self._after} if self._after is not None else {}
            self.host.pack(fill="x",pady=(1,0),**placement)
        if len(self.records)>1:
            self.only.grid_remove()
            self.pick.configure(text=title+f"（共 {len(self.records)} 个）")
            self.pick.grid(row=0,column=1,sticky="w")
        else:
            self.pick.grid_remove()
            self.only.configure(text=title)
            self.only.grid(row=0,column=1,sticky="w")
        self.amount.configure(text=amount)
        self.when.configure(text=when,fg=GOLD if attention else INK)
        self.observed.configure(text=seen)
        self._reflow()

    def _reflow(self,_event=None):
        if not self.records or not self._copy:
            return
        p=self.panel
        width=max(1,p.winfo_width()-2*(p.winfo_pixels(p.cget("padx"))+p.winfo_pixels(p.cget("highlightthickness"))))
        picker=self.pick if len(self.records)>1 else self.only
        names=self.caption.winfo_reqwidth()+9+picker.winfo_reqwidth()
        split_names=names>width
        picker.grid_configure(row=int(split_names),column=0 if split_names else 1,sticky="w")
        top_split=names+16+self.observed.winfo_reqwidth()>width
        self.observed.grid(row=int(top_split),column=0 if top_split else 1,sticky="w" if top_split else "e")
        # Measure natural text, not the geometry left over from the last wrap.
        text_width=lambda label: int(label.tk.call("font","measure",label.cget("font"),label.cget("text")))
        split=text_width(self.amount)+20+text_width(self.when)>width
        self.when.configure(wraplength=width if split else 0)
        self.when.grid(row=int(split),column=0 if split else 1,sticky="w",padx=(0,0) if split else (20,0))
