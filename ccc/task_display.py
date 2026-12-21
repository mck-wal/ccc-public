"""Task table sizing and conservative explanations for legacy resume notes."""

from .store import STATES
from .typography import font

EXTERNAL_HANDOFF_LABEL = "原会话已接手"
_EXTERNAL_HANDOFF_PREFIX = "原会话已由外部接手"

_TASK_COLUMNS = (
    ("kind", "类型", 78, 68, False),
    ("rank", "优先级", 68, 60, False),
    ("folder", "分组", 88, 70, False),
    ("title", "名称", 220, 170, True),
    ("model", "模型", 160, 138, True),
    ("state", "状态", 126, 114, False),
    ("note", "说明", 285, 190, True),
)

def task_columns(scale=1):
    """Return stable column widths; flexible columns use spare room."""
    return tuple((key, title, int(width * scale), int(minimum * scale), stretch)
                 for key, title, width, minimum, stretch in _TASK_COLUMNS)

def task_state_label(state, note=None):
    """Keep external handoff distinct without changing the scheduler state."""
    if state == "stop" and isinstance(note, str) and note.startswith(_EXTERNAL_HANDOFF_PREFIX):
        return EXTERNAL_HANDOFF_LABEL
    return STATES[state]


# One vocabulary for the overview filters and table rows. A selected row uses
# the theme's selection colors, so the leading symbol and full label matter.
TASK_TONES = {
    "attention": ("需核对", "!", "#ffd08c", "#352c21"),
    "active": ("进行中", "▶", "#95c9ff", "#1d3041"),
    "queued": ("等待", "○", "#c6bbf4", "#29263a"),
    "paused": ("已暂停", "Ⅱ", "#ded0b4", "#2b2926"),
    "done": ("已结束", "✓", "#96dbb7", "#1c3029"),
    "inactive": ("已结束", "－", "#aebcc9", "#21272d"),
}
TASK_FILTERS = ("全部", "需核对", "进行中", "等待", "已暂停", "已结束")
TASK_DISPLAY_ORDER = ("state", "title", "kind", "note", "model", "rank", "folder")


def task_tone(row):
    return {"check":"attention", "sending":"active", "running":"active",
            "wait":"queued", "pause":"paused", "done":"done"}.get(row["state"],"inactive")


def task_matches(row, selected):
    return (selected=="全部" or selected==TASK_TONES[task_tone(row)][0]
            or selected==task_state_label(row["state"],row.get("note","")))


def task_badge(row):
    return TASK_TONES[task_tone(row)][1]+"  "+task_state_label(row["state"],row.get("note",""))


def task_kind(row):
    if row.get("followup_due"):
        return "原会话预约"
    return {"daily":"每天","weekdays":"工作日","weekly":"每周"}.get(
        row["pattern"],("网络重试" if row["network"] else "额度恢复") if row["kind"]=="resume" else "预约")


def configure_task_tree(tree):
    tree.configure(displaycolumns=TASK_DISPLAY_ORDER)
    for tag,(_group,_symbol,fg,bg) in TASK_TONES.items():
        tree.tag_configure("task-"+tag,foreground=fg,background=bg)


class TaskFilters:
    """One-click state filters with live counts, keyboard focus and text labels."""
    def __init__(self, parent, selected, layout):
        import tkinter as tk
        self.buttons={}
        self.selected=selected
        self.last=None
        controls=[]
        for name in TASK_FILTERS:
            fg=next((v[2] for v in TASK_TONES.values() if v[0]==name),"#e2eaf3")
            btn=tk.Button(parent,text=name+"  0",command=lambda n=name:selected.set(n),
                          font=font("label"),padx=7,pady=3,
                          bd=0,relief="flat",bg="#1e252b",fg=fg,activeforeground="#ffffff",
                          activebackground="#344656",cursor="hand2",takefocus=True,
                          highlightthickness=1,highlightbackground="#35414b",highlightcolor="#b5d9ff")
            btn.bind("<Return>",lambda event,b=btn:(b.invoke(),"break")[-1])
            self.buttons[name]=btn
            controls.append((btn,(0,4),False))
        layout(parent,controls)

    def update(self, scoped, selected):
        counts=dict.fromkeys(TASK_FILTERS,0)
        counts["全部"]=len(scoped)
        for row in scoped:
            counts[TASK_TONES[task_tone(row)][0]]+=1
        signature=(tuple(counts.values()),selected)
        if self.last==signature:
            return
        self.last=signature
        for name,b in self.buttons.items():
            on=name==selected
            b.configure(text=f"{name}  {counts[name]}",relief="sunken" if on else "flat",
                        bg="#304457" if on else "#1e252b",
                        highlightbackground="#8cb6d8" if on else "#35414b")

def resume_explanation(note):
    """Explain only occupancy proven by the stored note."""
    text = str(note or "")
    if "原会话正由另一写者占用" in text or "原会话仍由另一写者占用" in text:
        return ("明确的写入占用：CCC 未发送续接正文。\n"
                "如已手动继续，无需重新排队；先确认原会话当前轮次。")
    if text.startswith("原会话校验失败，正文未发送。"):
        return ("提交前校验未通过，未发送。旧版未记录具体原因。\n"
                "常见原因可能包括会话状态、模型、目录或权限信息校验不匹配；本记录无法确认具体原因。"
                "如已手动继续，无需重新排队。")
    return ""
