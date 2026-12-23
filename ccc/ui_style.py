"""Small CCC UI primitives: shared hierarchy and locally drawn navigation icons."""
import tkinter as tk


def motion_allowed(widget):
    """Honor Windows' client-area animation preference; fail quiet/static."""
    if widget.tk.call("tk","windowingsystem") != "win32":
        return False
    try:
        from ctypes import byref, c_int, windll
        enabled = c_int()
        return bool(windll.user32.SystemParametersInfoW(0x1042,0,byref(enabled),0) and enabled.value)
    except (AttributeError,OSError):
        return False

SHORT={"自动开启用量":"开窗用量","任务中心":"任务","运行记录":"日志","更多工具":"工具"}
PATHS={
 "概览": ["3,8 8,3 13,8 13,13 9,13 9,10 7,10 7,13 3,13 3,8"],
 "用量统计":["3,13 13,13","5,11 5,8","8,11 8,5","11,11 11,3"],
 "自动开启用量":["3,3 13,3 13,12 3,12 3,3","8,3 8,12","3,7 13,7","2,14 14,14"],
 "额度历史":["3,5 3,3 6,3","3,4 8,3 12,5 13,8 12,12 8,14 4,12","8,5 8,8 11,9"],
 "模型天梯":["2,13 5,13 5,10 8,10 8,7 11,7 11,4 14,4","2,15 15,15"],
 "重置雷达":["1,8 3,5 5,3 8,2 11,3 13,5 15,8","3,11 5,8 8,6 11,8 13,11","5,14 6,12 8,10 10,12 11,14"],
 "任务中心":["5,4 3,4 3,13 13,13 13,4 11,4","5,2 11,2 11,5 5,5 5,2","5,9 7,11 11,7"],
 "运行记录":["4,2 10,2 13,5 13,14 4,14 4,2","10,2 10,5 13,5","6,8 11,8","6,11 11,11"],
 "更多工具":["3,3 7,3 7,7 3,7 3,3","10,3 14,3 14,7 10,7 10,3","3,10 7,10 7,14 3,14 3,10","10,10 14,10 14,14 10,14 10,10"],
 "设置":["3,4 13,4","3,8 13,8","3,12 13,12","6,2 6,6","10,6 10,10","7,10 7,14"],
}
def icon(master,title,fg,scale=1):
    factor=max(1,float(scale))
    size=round(18*factor)
    img=tk.PhotoImage(master=master,width=size,height=size)
    color=fg
    radius=max(0,round(factor)-1)
    for line in PATHS.get(title,["4,4 12,4 12,12 4,12 4,4"]):
        points=[tuple(round((int(n)+1)*factor) for n in p.split(",")) for p in line.split()]
        for (x,y),(x2,y2) in zip(points,points[1:]):
            length=max(abs(x2-x),abs(y2-y),1)
            for i in range(length+1):
                a,b=round(x+(x2-x)*i/length),round(y+(y2-y)*i/length)
                img.put(color,to=(max(0,a-radius),max(0,b-radius),min(size,a+radius+1),min(size,b+radius+1)))
    return img

def buttons(style,scale,fg,focus):
    def px(l,v):return (max(l,round(v*scale)))
    style.configure("TButton",padding=(px(10,11),px(6,7)),background="#2a333b",
                    foreground=fg,bordercolor="#465360",borderwidth=1,
                    relief="flat",anchor="center",width=0,focuscolor=focus)
    style.map("TButton",background=[("disabled","#1e252b"),("pressed","#3b4e60"),("active","#394a59")],
              foreground=[("disabled","#85919a")],
              bordercolor=[("disabled","#2e3942"),("focus",focus),("active","#657b90")])
    style.configure("Primary.TButton",background="#2a67ad",foreground="#ffffff",bordercolor="#4586c9")
    style.map("Primary.TButton",background=[("disabled","#253748"),("pressed","#1f528d"),("active","#397fc8")],
              foreground=[("disabled","#9aabba")],bordercolor=[("focus","#acd2ff"),("active","#79b5fa")])
    style.configure("Quiet.TButton",background="#1c252b",bordercolor="#34414c",foreground="#bfccd7")
    style.configure("Danger.TButton",background="#382931",foreground="#ffbdc7",bordercolor="#6d424f")
    style.map("Danger.TButton",background=[("disabled","#23282e"),("pressed","#5e353e"),("active","#4d303a")],
              bordercolor=[("focus","#ffadbd"),("active","#a96375")])
    style.configure("Calendar.TButton",padding=(px(13,14),px(8,9)),background="#273a4a",
                    foreground="#d9edff",bordercolor="#526c84")
    style.configure("TMenubutton",padding=(px(10,11),px(6,7)),background="#2a333b",
                    foreground=fg,bordercolor="#465360",borderwidth=1)
    style.map("TMenubutton",background=[("disabled","#1e252b"),("pressed","#3b4e60"),("active","#394a59")],
              foreground=[("disabled","#85919a")],bordercolor=[("focus",focus)])


# Preferred semantic colors for dark-theme tables outside the task center.
AUX_TABLE_TONES = {
    "neutral": ("#d3dde7", "#181e25", "#1c242d"),
    "active": ("#b8d9ff", "#1d3043", "#243850"),
    "attention": ("#ffdc9c", "#352b21", "#3d3024"),
    "done": ("#a5e4c6", "#1d3028", "#244036"),
    "error": ("#ffb8c3", "#38262e", "#402932"),
}


def install_aux_table_colors(tree):
    for tone,(fg,even,odd) in AUX_TABLE_TONES.items():
        for index,bg in enumerate((even,odd)):
            tree.tag_configure(aux_table_tag(tone,index),foreground=fg,background=bg)


def aux_table_tag(tone,index):
    return f"aux-{tone}-{index%2}"
