"""Windows entry point. No scheduled actions unless individually enabled."""
import ctypes
from ctypes import wintypes as w
import os
import sys
import threading
from pathlib import Path

def main():
    import tkinter as tk
    from tkinter import messagebox
    from ccc import ui, shell, rpc, quota, sessions
    from ccc.engine import Engine
    from ccc.store import Store
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.CreateMutexW.argtypes=[w.LPVOID,w.BOOL,w.LPCWSTR]
    k.CreateMutexW.restype=w.HANDLE
    k.CreateEventW.argtypes=[w.LPVOID,w.BOOL,w.BOOL,w.LPCWSTR]
    k.CreateEventW.restype=w.HANDLE
    k.SetEvent.argtypes=[w.HANDLE]
    k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD]
    k.CloseHandle.argtypes=[w.HANDLE]
    guard=k.CreateMutexW(None,False,"Local\\CCC.ControlCenter.v01")
    exists=ctypes.get_last_error()==183
    display=k.CreateEventW(None,False,False,"Local\\CCC.ControlCenter.v01.show")
    if not guard or not display:
        raise ctypes.WinError(ctypes.get_last_error())
    if exists:
        if "--tray" not in sys.argv:
            k.SetEvent(display)
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except OSError:
        pass
    folder=Path(os.environ['LOCALAPPDATA'])/'CodexControlCenter'
    folder.mkdir(exist_ok=True)
    db=Store(folder/'ccc.sqlite3')
    engine=Engine(db,rpc,quota,sessions)
    from ccc.reset_radar import ResetRadar
    radar=ResetRadar(folder/'reset_radar.json')
    engine.radar_observer=radar.observe
    db.set(quota={},last_probe=0)
    worker=threading.Thread(target=engine.run,daemon=True)
    root=tk.Tk()
    icon_path=Path(__file__).resolve().parent/'assets'/'ccc.ico'
    try:
        root.iconbitmap(str(icon_path))
    except tk.TclError as exc:
        db.log(f"窗口图标加载失败：{type(exc).__name__}")
    root.withdraw()
    root.title("Codex Control Center")
    closing=False
    def show():
        if not closing:
            root.deiconify()
            root.lift()
    def wait_shutdown():
        if worker.is_alive():
            root.after(100,wait_shutdown)
            return
        tray.stop()
        root.destroy()
    def quit_app():
        nonlocal closing
        if closing:
            return
        if not engine.request_shutdown():
            messagebox.showinfo("任务执行中","正在提交或跟踪任务，退出可能中断本轮执行。请等待本轮结束后再退出。",parent=root)
            return
        closing=True
        root.withdraw()
        wait_shutdown()
    def check_display():
        if not closing:
            if k.WaitForSingleObject(display,0)==0:
                show()
            if db.alerts:
                with db.lock:
                    count=len(db.alerts)
                    message=db.alerts[-1]
                    db.alerts.clear()
                if count>1:
                    message+=f"（共 {count} 条更新）"
                if tray_ok and not tray.alert(message):
                    db.log("通知未显示，请查看任务中心")
            radar.refresh()
            for message in radar.drain_alerts():
                if not tray_ok or not tray.alert(message,title="CCC · 重置雷达"):
                    db.log("重置雷达通知未显示，请查看重置雷达")
            root.after(450,check_display)
    tray=shell.Tray(root,show,quit_app)
    tray.quick_menu=ui.build(root,db,engine.wake,shell.get_startup,shell.set_startup,quit_app,tray.set_tip,radar=radar)
    tray_ok=tray.start()
    root.protocol("WM_DELETE_WINDOW",root.withdraw if tray_ok else quit_app)
    if not tray_ok and "--background-upgrade" in sys.argv:
        db.log("升级后托盘未就绪，未显示窗口")
        root.destroy()
        db.close()
        return
    if not tray_ok:
        db.log("托盘不可用，关闭窗口将退出")
    if "--tray" not in sys.argv or not tray_ok:
        show()
    else:
        root.withdraw()
    from ccc import __version__
    worker.start()
    db.log("CCC "+__version__+" · 后台已启动")
    check_display()
    try:
        root.mainloop()
    finally:
        engine.stop.set()
        engine.wake()
        if not worker.is_alive():
            db.close()
        k.CloseHandle(display)
        k.CloseHandle(guard)

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        if "--background-upgrade" in sys.argv:
            raise
        ctypes.windll.user32.MessageBoxW(None,"启动失败，请查看 Python 环境及程序文件。\n"+type(exc).__name__,"Codex Control Center",16)
        raise
