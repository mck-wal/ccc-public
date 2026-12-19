"""Optional per-user start and Windows notification icon. No interactive automation."""
import queue
import ctypes as c
from ctypes import wintypes as w
import subprocess
import sys
import winreg
from pathlib import Path

RUN=r"Software\Microsoft\Windows\CurrentVersion\Run"
KEY="CodexControlCenter"
def command():
    exe=Path(sys.executable).with_name("pythonw.exe")
    if not exe.is_file():
        raise FileNotFoundError("未找到 pythonw.exe")
    return subprocess.list2cmdline([str(exe),"-B",str(Path(__file__).resolve().parents[1]/"CCC.pyw"),"--tray"])
def startup_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,RUN) as key:
            return winreg.QueryValueEx(key,KEY)[0]
    except FileNotFoundError:
        return None
def get_startup():
    return startup_value()==command()
def set_startup(enabled):
    old=startup_value()
    value=command()
    if old is not None and old!=value:
        raise RuntimeError("同名启动项属于其他路径，请核对")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,RUN,0,winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key,KEY,0,winreg.REG_SZ,value)
        elif old:
            winreg.DeleteValue(key,KEY)
    if get_startup()!=bool(enabled):
        raise OSError("启动项回读失败")

P=c.c_void_p
U=w.UINT
L=c.c_ssize_t
W=c.c_size_t
CALLBACK=c.WINFUNCTYPE(L,w.HWND,U,W,L)
class Icon(c.Structure):
    _fields_=[("cbSize",w.DWORD),("hWnd",w.HWND),("uID",U),("uFlags",U),
              ("uCallbackMessage",U),("hIcon",w.HICON),("szTip",w.WCHAR*128),
              ("dwState",w.DWORD),("dwStateMask",w.DWORD),("szInfo",w.WCHAR*256),
              ("version",U),("title",w.WCHAR*64),("infoFlags",w.DWORD),
              ("guid",c.c_ubyte*16),("balloon",w.HICON)]
def signature(dll,name,ret,*args):
    f=getattr(dll,name)
    f.restype=ret
    f.argtypes=args
    return f

class Tray:
    """Use the Tk message pump and subclass helper, keeping Tk on the main thread."""
    def __init__(self,root,show,quit_app):
        self.root,self.show,self.quit=root,show,quit_app
        self.hwnd=None
        self.actions=queue.Queue(maxsize=32)
        self.quick_menu=None
        self.poll_id=None
        self.user=u=c.WinDLL("user32",use_last_error=True)
        self.com=common=c.WinDLL("comctl32",use_last_error=True)
        self.cbtype=c.WINFUNCTYPE(L,w.HWND,U,W,L,W,W)
        self.install=signature(common,"SetWindowSubclass",w.BOOL,w.HWND,self.cbtype,W,W)
        self.remove=signature(common,"RemoveWindowSubclass",w.BOOL,w.HWND,self.cbtype,W)
        self.previous=signature(common,"DefSubclassProc",L,w.HWND,U,W,L)
        self.notify=signature(c.WinDLL("shell32"),"Shell_NotifyIconW",w.BOOL,w.DWORD,c.POINTER(Icon))
        self.icon=signature(u,"LoadIconW",w.HICON,P,P)
        self.load_image=signature(u,"LoadImageW",w.HICON,w.HINSTANCE,w.LPCWSTR,U,c.c_int,c.c_int,U)
        self.destroy_icon=signature(u,"DestroyIcon",w.BOOL,w.HICON)
        self.icon_path=Path(__file__).resolve().parents[1]/"assets"/"ccc.ico"
        self.hicon=None
        self.owns_hicon=False
        self.register=signature(u,"RegisterWindowMessageW",U,w.LPCWSTR)
        self.create=signature(u,"CreatePopupMenu",w.HMENU)
        self.append=signature(u,"AppendMenuW",w.BOOL,w.HMENU,U,W,w.LPCWSTR)
        self.coords=signature(u,"GetCursorPos",w.BOOL,c.POINTER(w.POINT))
        self.track=signature(u,"TrackPopupMenu",U,w.HMENU,U,c.c_int,c.c_int,c.c_int,w.HWND,P)
        self.destroy=signature(u,"DestroyMenu",w.BOOL,w.HMENU)
        self.focus=signature(u,"SetForegroundWindow",w.BOOL,w.HWND)
    def _enqueue(self,action):
        try:
            self.actions.put_nowait(action)
        except queue.Full:
            pass
    def _drain_actions(self):
        self.poll_id=None
        try:
            while True:
                try:
                    action=self.actions.get_nowait()
                except queue.Empty:
                    break
                if action=="show":
                    self.show()
                elif action=="menu":
                    self.menu()
        finally:
            if self.hwnd:
                self.poll_id=self.root.after(100,self._drain_actions)
    def menu(self):
        shortcuts=list(self.quick_menu()) if self.quick_menu else []
        menu=self.create()
        if not menu:
            return
        try:
            self.append(menu,0,1,"打开控制中心")
            for number,(text,_) in enumerate(shortcuts,10):
                self.append(menu,0,number,text)
            if shortcuts:
                self.append(menu,0x800,0,None)
            self.append(menu,0,2,"退出")
            pt=w.POINT()
            self.coords(c.byref(pt))
            self.focus(self.hwnd)
            cmd=self.track(menu,0x102,pt.x,pt.y,0,self.hwnd,None)
        finally:
            self.destroy(menu)
        if cmd in (1,2):
            self.root.after_idle(self.show if cmd==1 else self.quit)
        elif 10<=cmd<10+len(shortcuts):
            self.root.after_idle(shortcuts[cmd-10][1])
    def set_tip(self,text):
        if not self.hwnd:
            return False
        tip=text.replace("\x00","").encode("utf-16-le")[:254].decode("utf-16-le","ignore")
        if self.info.szTip==tip:
            return True
        update=Icon(c.sizeof(Icon),self.hwnd,1,4)
        update.szTip=tip
        if not self.notify(1,c.byref(update)):
            return False
        self.info.szTip=tip
        return True
    def handler(self,hwnd,msg,wp,lp,ident,data):
        if msg==self.message and wp==1:
            if lp==0x202:
                self._enqueue("show")
            elif lp==0x205:
                self._enqueue("menu")
            return 0
        if msg==self.taskbar and self.taskbar:
            self.notify(0,c.byref(self.info))
        return self.previous(hwnd,msg,wp,lp)
    def start(self):
        self.root.update_idletasks()
        self.hwnd=self.root.winfo_id()
        self.message=self.register("CCC.Tray.Callback.v01")
        self.taskbar=self.register("TaskbarCreated")
        self.cb=self.cbtype(self.handler)
        if not self.message or not self.install(self.hwnd,self.cb,1,0):
            self.hwnd=None
            return False
        self.hicon=self.load_image(None,str(self.icon_path),1,0,0,0x10)
        self.owns_hicon=bool(self.hicon)
        if not self.hicon:
            self.hicon=self.icon(None,32512)
        if not self.hicon:
            self.remove(self.hwnd,self.cb,1)
            self.hwnd=None
            return False
        self.info=Icon(c.sizeof(Icon),self.hwnd,1,7,self.message,self.hicon,"CCC · Codex Control Center")
        if not self.notify(0,c.byref(self.info)):
            self.stop()
            return False
        self.poll_id=self.root.after(100,self._drain_actions)
        return True
    def alert(self,message,*,title=None):
        if not self.hwnd:
            return False
        info=Icon(c.sizeof(Icon),self.hwnd,1,16)
        info.title=(title or "CCC · 任务动态")[:63]
        info.szInfo=message[:180]
        info.infoFlags=1
        return bool(self.notify(1,c.byref(info)))
    def stop(self):
        if self.poll_id is not None:
            try:
                self.root.after_cancel(self.poll_id)
            except Exception:
                pass
            self.poll_id=None
        if self.hwnd:
            self.notify(2,c.byref(self.info))
            self.remove(self.hwnd,self.cb,1)
            self.hwnd=None
        if self.hicon and self.owns_hicon:
            self.destroy_icon(self.hicon)
        self.hicon=None
        self.owns_hicon=False
