"""Explicit opt-in: run CCC regression on an inactive Win32 desktop, never switch it."""
import contextlib
import ctypes as c
from ctypes import wintypes as w
import gc
import os
from pathlib import Path
from subprocess import list2cmdline
import sys
import tempfile
import unittest

def api(lib,name,rest,*args):
    f=getattr(c.WinDLL(lib,use_last_error=True),name)
    f.restype,f.argtypes=rest,args
    return f

def desktop_name(handle):
    buf=c.create_unicode_buffer(256)
    f=api("user32","GetUserObjectInformationW",w.BOOL,w.HANDLE,c.c_int,w.LPVOID,w.DWORD,c.POINTER(w.DWORD))
    if not handle or not f(handle,2,buf,c.sizeof(buf),None): raise c.WinError(c.get_last_error())
    return buf.value

def input_desktop():
    h=api("user32","OpenInputDesktop",w.HANDLE,w.DWORD,w.BOOL,w.DWORD)(0,False,1)
    try: return desktop_name(h)
    finally:
        if h: api("user32","CloseDesktop",w.BOOL,w.HANDLE)(h)

def assert_isolated(tag):
    tid=api("kernel32","GetCurrentThreadId",w.DWORD)()
    h=api("user32","GetThreadDesktop",w.HANDLE,w.DWORD)(tid)
    if not tag.startswith("CCC-Radar-Test-") or desktop_name(h)!=tag or input_desktop()==tag:
        raise RuntimeError("Isolation guard refused to run Tk tests")

class _TkSafeTestResult(unittest.TextTestResult):
    """Reclaim cyclic Tk fixtures on the UI thread between independent cases."""

    def startTest(self, test):
        # unittest drops the previous case after stopTest. Destroyed Tk
        # widget/variable cycles must be collected here, before the next
        # case starts a data worker that could otherwise trigger collection.
        gc.collect()
        super().startTest(test)

    def stopTestRun(self):
        gc.collect()
        super().stopTestRun()


def child(tag,temp,patterns):
    assert_isolated(tag)
    for key in ("LOCALAPPDATA","APPDATA","CODEX_HOME","TEMP","TMP"):
        folder=temp/key
        folder.mkdir()
        os.environ[key]=str(folder)
    os.environ["CCC_ISOLATED_UI"]="1"
    os.environ["CCC_TEST_DESKTOP"]=tag
    sys.path.insert(0,str(Path.cwd()))
    with (temp/"log.txt").open("w",encoding="utf-8") as out,contextlib.redirect_stdout(out),contextlib.redirect_stderr(out):
        print("Verified private desktop",tag,flush=True)
        suite=unittest.TestSuite(unittest.defaultTestLoader.discover("tests",pattern=p)
                                 for p in (patterns or ["test*.py"]))
        result=unittest.TextTestRunner(stream=out,verbosity=1,resultclass=_TkSafeTestResult).run(suite)
        assert_isolated(tag)
    return int(not result.wasSuccessful())

class Startup(c.Structure):
    _fields_=[("cb",w.DWORD),("lpReserved",w.LPWSTR),("lpDesktop",w.LPWSTR),("lpTitle",w.LPWSTR),
              *((k,w.DWORD) for k in ("x","y","xs","ys","xc","yc","fill","flags")),
              ("show",w.WORD),("reservedBytes",w.WORD),("reserved",w.LPVOID),
              ("stdin",w.HANDLE),("stdout",w.HANDLE),("stderr",w.HANDLE)]

class Process(c.Structure):
    _fields_=[("process",w.HANDLE),("thread",w.HANDLE),("pid",w.DWORD),("tid",w.DWORD)]

def launch(patterns):
    tag=f"CCC-Radar-Test-{os.getpid()}"
    before=input_desktop()
    create=api("user32","CreateDesktopW",w.HANDLE,w.LPCWSTR,w.LPCWSTR,w.LPVOID,w.DWORD,w.DWORD,w.LPVOID)
    close=api("user32","CloseDesktop",w.BOOL,w.HANDLE)
    desk=create(tag,None,None,0,0x01ff,None)
    if not desk: raise c.WinError(c.get_last_error())
    proc=Process()
    wait=api("kernel32","WaitForSingleObject",w.DWORD,w.HANDLE,w.DWORD)
    close_handle=api("kernel32","CloseHandle",w.BOOL,w.HANDLE)
    try:
        with tempfile.TemporaryDirectory(prefix="ccc-isolated-") as folder:
            startup=Startup(cb=c.sizeof(Startup),lpDesktop=tag)
            arguments=c.create_unicode_buffer(list2cmdline([sys.executable,"-B",str(Path(__file__).resolve()),
                                                           "--child",tag,folder,*patterns]))
            run=api("kernel32","CreateProcessW",w.BOOL,w.LPCWSTR,w.LPWSTR,w.LPVOID,w.LPVOID,w.BOOL,
                    w.DWORD,w.LPVOID,w.LPCWSTR,c.POINTER(Startup),c.POINTER(Process))
            if not run(sys.executable,arguments,None,None,False,0x08004000,None,str(Path.cwd()),c.byref(startup),c.byref(proc)):
                raise c.WinError(c.get_last_error())
            close_handle(proc.thread)
            code=w.DWORD()
            if wait(proc.process,150000)!=0:
                api("kernel32","TerminateProcess",w.BOOL,w.HANDLE,w.UINT)(proc.process,124)
                if wait(proc.process,10000)!=0: raise RuntimeError("Isolated test process did not exit")
            if not api("kernel32","GetExitCodeProcess",w.BOOL,w.HANDLE,c.POINTER(w.DWORD))(proc.process,c.byref(code)):
                raise c.WinError(c.get_last_error())
            log=Path(folder)/"log.txt"
            if log.exists(): print(log.read_text(encoding="utf-8"),end="")
            else: print("Isolated child exited without test output",file=sys.stderr)
    finally:
        if proc.process: close_handle(proc.process)
        if not close(desk): raise c.WinError(c.get_last_error())
        print("Private desktop closed; input desktop unchanged:",input_desktop()==before,flush=True)
    return code.value

if __name__=="__main__":
    args=sys.argv[1:]
    if args[:1]==["--child"]:
        raise SystemExit(child(args[1],Path(args[2]),args[3:]))
    raise SystemExit(launch(args))
