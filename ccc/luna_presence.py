"""LUNA-first opening admission on Windows. No process control or model access."""
import ctypes as ct
from ctypes import wintypes as wt
from functools import lru_cache
import ntpath
import os
from pathlib import Path
import re
import struct
import threading
import time

MUTEX_NAME=r"Local\QuotaLunaDesktop4"
PIPE_NAME=r"\\.\pipe\OpenClawQuotaWindowMainV1"
MARKERS=tuple(x.encode("utf-16le") for x in (
    r"Local\QuotaLunaDesktop", r"Local\QuotaLunaShow", "luna.cjs", "QuotaLuna"))
MAX_IMAGE=32*1024*1024


def application_image(data):
    """Recognize this application's PE and stable protocol markers, not just its filename."""
    if len(data)<128 or data[:2]!=b"MZ":
        return False
    pe=struct.unpack_from("<I",data,60)[0]
    return pe+4<len(data) and data[pe:pe+4]==b"PE\0\0" and all(x in data for x in MARKERS)


@lru_cache(maxsize=12)
def _cached_image(path,size,mtime):
    if size>MAX_IMAGE:
        return None
    with open(path,"rb") as f:
        data=f.read(MAX_IMAGE+1)
    if len(data)!=size:
        return None
    return application_image(data)


def image_matches(path):
    try:
        meta=Path(path).stat()
        return _cached_image(os.fspath(path),meta.st_size,meta.st_mtime_ns)
    except (OSError,ValueError):
        return None


def _bind(k,name,result,*args):
    f=getattr(k,name)
    f.argtypes,f.restype=args,result
    return f


def _mutex(k,name=MUTEX_NAME):
    d=wt.DWORD
    op=_bind(k,"OpenMutexW",wt.HANDLE,d,wt.BOOL,wt.LPCWSTR)
    wait=_bind(k,"WaitForSingleObject",d,wt.HANDLE,d)
    close=_bind(k,"CloseHandle",wt.BOOL,wt.HANDLE)
    release=_bind(k,"ReleaseMutex",wt.BOOL,wt.HANDLE)
    handle=op(0x00100001,False,name)  # SYNCHRONIZE | MUTEX_MODIFY_STATE
    if not handle:
        return "absent" if ct.get_last_error()==2 else "unknown"
    try:
        state=wait(handle,0)
        if state==258: # Another thread owns the named LUNA lifecycle mutex.
            return "running"
        if state in (0,0x80):
            return "absent" if release(handle) else "unknown"
        return "unknown"
    finally:
        close(handle)


def _image_names():
    """A renamed registered executable is also a candidate; no fixed installation directory."""
    names={"lunastudio.exe"}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
            value,_=winreg.QueryValueEx(key,"OpenClawQuotaLuna")
        if isinstance(value,str):
            m=re.match(r'^\s*(?:"([^"]+\.exe)"|(\S+\.exe))(?:\s|$)',value,re.I)
            if m:
                names.add(ntpath.basename(m.group(1) or m.group(2)).casefold())
    except (OSError,ImportError):
        pass
    return names


def _candidates(k):
    d=wt.DWORD
    class Entry(ct.Structure):
        _fields_=[("dwSize",d),("cntUsage",d),("pid",d),("heap",ct.c_size_t),
                  ("module",d),("threads",d),("parent",d),("priority",wt.LONG),
                  ("flags",d),("exe",wt.WCHAR*260)]
    names=_image_names()
    snap=_bind(k,"CreateToolhelp32Snapshot",wt.HANDLE,d,d)(2,0)
    if snap in (None,ct.c_void_p(-1).value):
        return None
    close=_bind(k,"CloseHandle",wt.BOOL,wt.HANDLE)
    found=[]
    try:
        first=_bind(k,"Process32FirstW",wt.BOOL,wt.HANDLE,ct.POINTER(Entry))
        nxt=_bind(k,"Process32NextW",wt.BOOL,wt.HANDLE,ct.POINTER(Entry))
        op=_bind(k,"OpenProcess",wt.HANDLE,d,wt.BOOL,d)
        path_of=_bind(k,"QueryFullProcessImageNameW",wt.BOOL,wt.HANDLE,d,wt.LPWSTR,ct.POINTER(d))
        row=Entry();row.dwSize=ct.sizeof(row)
        valid=first(snap,ct.byref(row))
        if not valid:
            return None
        while valid:
            if row.exe.casefold() in names:
                handle=op(0x1000,False,row.pid)
                if handle:
                    try:
                        size=d(32768);buf=ct.create_unicode_buffer(size.value)
                        found.append(buf.value if path_of(handle,0,buf,ct.byref(size)) else None)
                    finally:
                        close(handle)
                else:
                    # Exited process is harmless; unknown rights are not evidence of absence.
                    if ct.get_last_error()!=87:
                        found.append(None)
            valid=nxt(snap,ct.byref(row))
        return found if ct.get_last_error()==18 else None
    finally:
        close(snap)


def classify(mutex,candidates,checked=image_matches):
    if mutex=="running":
        return "running"
    if mutex!="absent" or candidates is None:
        return "unknown"
    # Same-name unrelated executables do not prove LUNA is running. A verified
    # image without this session's mutex may be a starting process, another session,
    # or the read-only diagnostic mode: conservatively wait, not a positive claim.
    for path in candidates:
        if path is None or checked(path) is not False:
            return "unknown"
    return "absent"


def read():
    if os.name!="nt":
        return "unknown"
    try:
        k=ct.WinDLL("kernel32",use_last_error=True)
        mutex=_mutex(k)
        return mutex if mutex=="running" else classify(mutex,_candidates(k))
    except (OSError,ValueError,AttributeError,OverflowError):
        return "unknown"


class Gate:
    """Only repeated, time-separated absence permits takeover; failures reset the grace period."""
    def __init__(self,reader=read,clock=time.monotonic,grace=10):
        self.reader,self.clock,self.grace=reader,clock,grace
        self.lock=threading.RLock()
        self.since=None
        self.state="unknown"

    def sample(self):
        with self.lock:
            try:
                evidence=self.reader()
            except Exception:
                evidence="unknown"
            now=self.clock()
            if evidence!="absent":
                self.since=None
                self.state="running" if evidence=="running" else "unknown"
            else:
                if self.since is None or now<self.since:
                    self.since=now
                self.state="clear" if now-self.since>=self.grace else "waiting"
            return self.state


class PipeLease:
    """Owns an interoperable LUNA Node pipe server lock, not a connection to LUNA."""
    def __init__(self,k,handle):
        self.k,self.handle=k,handle
    def close(self):
        handle,self.handle=self.handle,None
        if handle:
            _bind(self.k,"CloseHandle",wt.BOOL,wt.HANDLE)(handle)


def reserve_pipe(name=PIPE_NAME):
    """Non-blocking FILE_FLAG_FIRST_PIPE_INSTANCE; failure -> do not send.

    The LUNA Node app already treats a second server binding as busy and retries
    on its next scan. No server connection, reads, writes or control messages.
    """
    if os.name!="nt":
        return None
    try:
        k=ct.WinDLL("kernel32",use_last_error=True)
        d=wt.DWORD
        create=_bind(k,"CreateNamedPipeW",wt.HANDLE,wt.LPCWSTR,d,d,d,d,d,d,wt.LPVOID)
        handle=create(name,0x00080003,1,1,4096,4096,0,None)
        if handle in (None,ct.c_void_p(-1).value):
            return None
        return PipeLease(k,handle)
    except (OSError,ValueError,AttributeError):
        return None
