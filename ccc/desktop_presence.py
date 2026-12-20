"""Read-only desktop presence: inspect process names/paths, never start or stop Codex."""
import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path, PureWindowsPath
from functools import lru_cache
import xml.etree.ElementTree as ET


FAMILY="OpenAI.Codex_2p2nqsd0c76g0"


def manifest_main(root, raw):
    # An unknown executable layout means unknown, not a disconnected client.
    tree=ET.fromstring(raw)
    main=tree.find('./{*}Applications/{*}Application[@Id="App"]')
    if main is None:
        return None
    name=PureWindowsPath(main.get("Executable",""))
    kind={PureWindowsPath("app/Codex.exe"):"open",
          PureWindowsPath("app/ChatGPT.exe"):"host"}.get(name)
    return (PureWindowsPath(root)/name,kind) if kind else None


@lru_cache(maxsize=4)
def _package_main(root):
    return manifest_main(root,(Path(root)/"AppxManifest.xml").read_bytes())


def _registered(k):
    """Current-user package identity and versioned installation root, not PATH."""
    u=ct.c_uint32
    get=k.GetPackagesByPackageFamily
    get.argtypes=(wt.LPCWSTR,ct.POINTER(u),ct.POINTER(wt.LPWSTR),ct.POINTER(u),wt.LPWSTR)
    get.restype=wt.LONG
    n,sz=u(),u()
    if get(FAMILY,ct.byref(n),None,ct.byref(sz),None)!=122 or not 0<n.value<=16 or not 0<sz.value<65536:
        return []
    names=(wt.LPWSTR*n.value)(); buf=ct.create_unicode_buffer(sz.value)
    if get(FAMILY,ct.byref(n),names,ct.byref(sz),buf):
        return []
    locate=k.GetPackagePathByFullName
    locate.argtypes=(wt.LPCWSTR,ct.POINTER(u),wt.LPWSTR)
    locate.restype=wt.LONG
    results=[]
    for full in names[:n.value]:
        plen=u()
        if not full or locate(full,ct.byref(plen),None)!=122 or not 0<plen.value<=32768:
            return []
        data=ct.create_unicode_buffer(plen.value)
        if locate(full,ct.byref(plen),data):
            return []
        found=_package_main(data.value)
        if not found:
            return []
        results.append(found)
    return results


def classify(candidates, shell_seen, registered):
    if not registered:
        return "unknown"
    matches={PureWindowsPath(path):kind for path,kind in registered}
    ambiguous=False
    shared=False
    for raw in candidates:
        if raw is None:
            ambiguous=True
            continue
        kind=matches.get(PureWindowsPath(raw))
        if kind=="open":
            return "open"
        if kind=="host":
            shared=True
    if shared:
        return "host"  # shared ChatGPT/Codex host; individual tabs are not observable
    return "closed" if shell_seen and not ambiguous else "unknown"


def _read_windows():
    # Enumerating names is substantially cheaper than launching PowerShell/WMI on each check.
    # Only current-session Codex executables have their path inspected; never read command lines.
    k = ct.WinDLL("kernel32", use_last_error=True)
    def bind(name, result, *args):
        f=getattr(k,name)
        f.argtypes, f.restype=args,result
        return f
    registered=_registered(k)
    if not registered:return "unknown"
    wanted={path.name.casefold() for path,_ in registered}
    d=wt.DWORD
    class Entry(ct.Structure):
        _fields_=[("dwSize",d),("cntUsage",d),("pid",d),("heap",ct.c_size_t),
                  ("module",d),("threads",d),("parent",d),("priority",wt.LONG),
                  ("flags",d),("exe",wt.WCHAR*260)]
    session=bind("ProcessIdToSessionId",wt.BOOL,d,ct.POINTER(d))
    this=d()
    if not session(os.getpid(),ct.byref(this)):
        return "unknown"
    snap=bind("CreateToolhelp32Snapshot",wt.HANDLE,d,d)(2,0)
    if snap in (None,ct.c_void_p(-1).value):
        return "unknown"
    close=bind("CloseHandle",wt.BOOL,wt.HANDLE)
    try:
        first=bind("Process32FirstW",wt.BOOL,wt.HANDLE,ct.POINTER(Entry))
        nxt=bind("Process32NextW",wt.BOOL,wt.HANDLE,ct.POINTER(Entry))
        op=bind("OpenProcess",wt.HANDLE,d,wt.BOOL,d)
        path_of=bind("QueryFullProcessImageNameW",wt.BOOL,wt.HANDLE,d,wt.LPWSTR,ct.POINTER(d))
        en=Entry();en.dwSize=ct.sizeof(en)
        ok=first(snap,ct.byref(en))
        paths=[];shell=False
        while ok:
            name=en.exe.casefold()
            if name in wanted or name=="explorer.exe":
                sid=d()
                if not session(en.pid,ct.byref(sid)):
                    if name in wanted and ct.get_last_error()!=87:
                        paths.append(None)
                elif sid.value==this.value:
                    if name=="explorer.exe":
                        shell=True
                    else:
                        handle=op(0x1000,False,en.pid)
                        if handle:
                            try:
                                size=d(32768); buf=ct.create_unicode_buffer(size.value)
                                paths.append(buf.value if path_of(handle,0,buf,ct.byref(size)) else None)
                            finally:
                                close(handle)
                        elif ct.get_last_error()!=87:
                            paths.append(None)
            ok=nxt(snap,ct.byref(en))
        if ct.get_last_error()!=18:  # ERROR_NO_MORE_FILES: completed enumeration
            return "unknown"
        return classify(paths,shell,registered)
    finally:
        close(snap)


def read():
    if os.name != "nt":
        return "unknown"
    try:
        return _read_windows()
    except (OSError, ValueError, AttributeError, ET.ParseError):
        return "unknown"
