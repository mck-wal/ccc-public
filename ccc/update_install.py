"""Local, portable-only update transaction. Accepts only an externally authenticated ZIP."""
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile


class InstallError(ValueError):
    pass


_MAX_ZIP = 320 * 1024 * 1024
_MAX_PAYLOAD = 740 * 1024 * 1024
_MAX_FILE = 160 * 1024 * 1024
_MAX_MEMBERS = 12000
_MAX_MANIFEST = 4 * 1024 * 1024
_BOOT_TIMEOUT = 32
_PARENT_TIMEOUT = 40
_BUFFER = 1024 * 1024
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_PLAN = re.compile(r"\.ccc-update-[a-f0-9]{16}-[a-z0-9_]{8}\Z")
_PORTABLE = re.compile(r"CCC-[0-9]+\.[0-9]+\.[0-9]+-win64\Z", re.IGNORECASE)
_REPARSE = 0x400
_UPDATE_MUTEX = "Local\\CCC.ControlCenter.v01.updater"
_APP_MUTEX = "Local\\CCC.ControlCenter.v01"
_MANIFEST = "ccc-package-manifest.json"
_STORE = "app/ccc/store.py"
_REQUIRED = {"CCC.exe", "app/CCC.pyw", "app/runtime/python.exe",
             "app/runtime/pythonw.exe", "app/ccc/__init__.py", _STORE}
_TOP = {"CCC.exe", "LICENSE.txt", "USE-POLICY.md", "launcher-source.cs",
        "开始使用.txt", "Uninstall-CCC.ps1", "Uninstall-CCC.cmd", _MANIFEST}
_PREFIXES = ("app/ccc/", "app/runtime/", "app/assets/", "Third-party-notices/")
_RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)", re.I)


def _version(v):
    if not isinstance(v, str) or not _VERSION.fullmatch(v):
        raise InstallError("无效的 CCC 版本")
    return tuple(map(int, v.split(".")))


def _absolute(value):
    if not isinstance(value, (str, os.PathLike)):
        raise InstallError("更新路径类型无效")
    p = Path(value)
    if not p.is_absolute() or ".." in p.parts:
        raise InstallError("更新需要本机绝对路径")
    if os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", p.drive):
        raise InstallError("更新不支持 UNC 或设备路径")
    if os.name == "nt" and any(":" in part for part in p.parts[1:]):
        raise InstallError("无效的 Windows 路径")
    return p


def _lstat(p):
    try:
        return p.lstat()
    except FileNotFoundError:
        return None


def _plain(p, *, missing=False):
    p = _absolute(p)
    for parent in reversed((p, *p.parents)):
        st = _lstat(parent)
        if st is None:
            if parent == p and missing:
                return p
            raise InstallError("找不到更新目录或文件")
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & _REPARSE:
            raise InstallError("不能通过链接或重解析路径更新")
        if parent != p and not stat.S_ISDIR(st.st_mode):
            raise InstallError("无效的更新路径")
    return p


def _path_key(p):
    return os.path.normcase(str(p))


def _fixed_drive(path):
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            raise InstallError("一键更新只支持本机固定磁盘")


def _portable_root(root):
    p = _plain(root)
    if not _PORTABLE.fullmatch(p.name) or not p.is_dir():
        raise InstallError("一键更新仅支持官方 Windows x64 便携目录")
    _fixed_drive(p)
    if any(_lstat(parent / ".git") is not None for parent in (p, *p.parents)):
        raise InstallError("不能覆盖源码仓库")
    user_dirs = [Path.home() / ".codex"]
    if os.environ.get("LOCALAPPDATA"):
        user_dirs.append(Path(os.environ["LOCALAPPDATA"]) / "CodexControlCenter")
    if os.environ.get("CODEX_HOME"):
        user_dirs.append(Path(os.environ["CODEX_HOME"]))
    for directory in user_dirs:
        directory = directory.absolute()
        if _path_key(directory) in {_path_key(item) for item in (p,*p.parents)}:
            raise InstallError("不能覆盖应用或 Codex 数据目录")
    return p


def _safe_name(rel, *, directory=False):
    if not isinstance(rel,str) or not rel or len(rel) > 240:
        raise InstallError("发行包文件名非法")
    parts = rel.split("/")
    for p in parts:
        if (not p or p in (".","..") or p.lower() == ".git" or p.endswith((" ","."))
                or set(p) & set('\\:"<>|?*') or not p.isprintable() or _RESERVED.match(p)):
            raise InstallError("发行包含有不安全的 Windows 路径")
    if directory:
        allowed = any(pre.startswith(rel+"/") or (rel+"/").startswith(pre) for pre in _PREFIXES)
    else:
        allowed = (rel in _TOP or rel in ("app/CCC.pyw","app/package_verify.py")
                   or rel.startswith(_PREFIXES))
        if rel.casefold().endswith((".db",".sqlite",".sqlite3",".sqlite3-wal",".sqlite3-shm")):
            allowed = False
    if not allowed:
        raise InstallError("发行包包含不受管理的文件")
    return parts


def _files_digest(stream):
    h = hashlib.sha256()
    for chunk in iter(lambda: stream.read(_BUFFER), b""):
        h.update(chunk)
    return h.hexdigest()


def _hash(path):
    p = _plain(path)
    if not p.is_file():
        raise InstallError("发行文件类型不正确")
    with p.open("rb") as stream:
        return _files_digest(stream)


def _pairs(pairs):
    data = {}
    for k, v in pairs:
        if k in data:
            raise InstallError("更新数据中存在重复键")
        data[k] = v
    return data


def _json(path, limit):
    p = _plain(path)
    if not p.is_file() or p.stat().st_size > limit:
        raise InstallError("更新信息或清单过大")
    with p.open("rb") as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise InstallError("更新信息或清单过大")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as exc:
        raise InstallError("更新信息或清单无法读取") from exc


def _manifest(root, version):
    data = _json(root / _MANIFEST, _MAX_MANIFEST)
    if (not isinstance(data,dict) or data.get("product") != "CodexControlCenter"
            or type(data.get("format")) is not int or data["format"] != 1
            or data.get("version") != version or not isinstance(data.get("files"),dict)):
        raise InstallError("便携版清单不匹配")
    files = data["files"]
    if not _REQUIRED <= files.keys() or len(files) > _MAX_MEMBERS or _MANIFEST in files:
        raise InstallError("便携版缺少必要文件")
    keys = set()
    for name, digest in files.items():
        _safe_name(name)
        key = name.casefold()
        if key in keys or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise InstallError("便携版清单文件校验值无效")
        keys.add(key)
    return files


def portable_install(install_root, current_version):
    """Fast eligibility only; the full ownership check happens before a write."""
    try:
        _version(current_version)
        root = _portable_root(install_root)
        _manifest(root,current_version)
        return True
    except (OSError, InstallError):
        return False


def _owned_tree(root, version, *, existing=False):
    files = _manifest(root, version)
    seen = set()
    dirs = {"/".join(k.split("/")[:i]) for k in files for i in range(1,len(k.split("/")))}
    stack = [root]
    count = 0
    while stack:
        folder = stack.pop()
        for p in folder.iterdir():
            _plain(p)
            count += 1
            if count > _MAX_MEMBERS * 2:
                raise InstallError("便携版文件数量超过限制")
            rel = p.relative_to(root).as_posix()
            if p.is_dir() and rel in dirs:
                stack.append(p)
            elif p.is_file() and rel in files:
                if not hmac.compare_digest(_hash(p),files[rel]):
                    raise InstallError("便携版包含已修改的文件，请手动更新")
                seen.add(rel)
            elif p.is_file() and rel == _MANIFEST:
                continue
            elif (existing and p.is_dir() and p.name == "__pycache__"
                  and p.parent.relative_to(root).as_posix() in dirs):
                # Retained in the previous package, never copied into the new one.
                if any(not _plain(child).is_file() or child.suffix != ".pyc" for child in p.iterdir()):
                    raise InstallError("便携版含额外文件，请手动更新")
            else:
                raise InstallError("便携版含额外文件，请手动更新以保留它们")
    if seen != files.keys():
        raise InstallError("当前便携版缺少受管理文件")
    return files


def _extract(archive, stage, version, digest, asset_size):
    _plain(archive)
    if not archive.is_file() or archive.stat().st_size != asset_size:
        raise InstallError("更新包大小不符")
    prefix = f"CCC-{version}-win64/"
    with archive.open("rb") as f:
        if os.fstat(f.fileno()).st_size != asset_size or not hmac.compare_digest(_files_digest(f),digest):
            raise InstallError("更新包 SHA-256 校验失败")
        f.seek(0)
        with ZipFile(f) as z:
            members = z.infolist()
            if not members or len(members) > _MAX_MEMBERS:
                raise InstallError("更新包文件数量超过限制")
            entries = {}
            zip_names = set()
            dirs = {}
            total = 0
            for info in members:
                name = info.filename
                if name.casefold() in zip_names:
                    raise InstallError("更新包内存在重复路径")
                zip_names.add(name.casefold())
                if (info.orig_filename != name or not name.startswith(prefix)
                        or info.flag_bits & 1 or info.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
                        or info.external_attr & _REPARSE):
                    raise InstallError("更新包含不受支持的文件")
                mode = stat.S_IFMT(info.external_attr >> 16)
                is_dir = info.is_dir()
                if mode not in (0, stat.S_IFDIR if is_dir else stat.S_IFREG):
                    raise InstallError("更新包不能包含软链接或特殊文件")
                rel = name[len(prefix):].removesuffix("/") if is_dir else name[len(prefix):]
                if not rel and is_dir and name == prefix:
                    continue
                parts = _safe_name(rel, directory=is_dir)
                key = rel.casefold()
                if key in entries or (key in dirs and (not is_dir or dirs[key] != rel)):
                    raise InstallError("更新包含重复或非唯一文件名")
                if is_dir:
                    dirs[key] = rel
                else:
                    if not (0 <= info.file_size <= _MAX_FILE):
                        raise InstallError("更新包包含过大的文件")
                    total += info.file_size
                    if total > _MAX_PAYLOAD:
                        raise InstallError("更新包解压空间超出限制")
                    entries[key] = (rel,info)
                for i in range(1,len(parts)):
                    parent = "/".join(parts[:i])
                    parent_key = parent.casefold()
                    if parent_key in entries or dirs.get(parent_key,parent) != parent:
                        raise InstallError("更新包目录名冲突")
                    dirs[parent_key] = parent
            if _MANIFEST.casefold() not in entries:
                raise InstallError("更新包缺少文件清单")
            if shutil.disk_usage(stage).free < total + 48 * 1024 * 1024:
                raise InstallError("同一磁盘的剩余空间不足")
            for rel,info in entries.values():
                dest = stage.joinpath(*rel.split("/"))
                dest.parent.mkdir(parents=True,exist_ok=True)
                _plain(dest,missing=True)
                read = 0
                with z.open(info) as src, dest.open("xb") as out:
                    while chunk := src.read(_BUFFER):
                        read += len(chunk)
                        if read > info.file_size:
                            raise InstallError("更新包声明的解压大小不符")
                        out.write(chunk)
                if read != info.file_size:
                    raise InstallError("更新包文件不完整")
        f.seek(0)
        if not hmac.compare_digest(_files_digest(f),digest):
            raise InstallError("更新包在解压期间发生变化")
    return _owned_tree(stage,version)


def _plan_prefix(root):
    suffix = hashlib.sha256(os.fsencode(_path_key(root))).hexdigest()[:16]
    return ".ccc-update-" + suffix + "-"


def _atomic(path, data):
    _plain(path,missing=True)
    scratch = path.with_name(path.name+".tmp")
    _plain(scratch,missing=True)
    with scratch.open("x",encoding="utf-8",newline="\n") as out:
        json.dump(data,out,ensure_ascii=False,separators=(",",":"))
        out.flush()
        os.fsync(out.fileno())
    os.replace(scratch,path)


def _plan(path):
    p = _plain(path)
    if not _PLAN.fullmatch(p.name) or not p.is_dir():
        raise InstallError("无效的更新事务目录")
    obj = _json(p/"plan.json",16384)
    if not isinstance(obj,dict) or obj.get("type") != "CCC install v1":
        raise InstallError("无法确认更新事务")
    root = _absolute(obj.get("root",""))
    if _path_key(root.parent) != _path_key(p.parent) or not p.name.startswith(_plan_prefix(root)):
        raise InstallError("更新事务不属于当前安装")
    _version(obj.get("before"))
    if _version(obj.get("after")) <= _version(obj["before"]):
        raise InstallError("拒绝降级或重复安装")
    if type(obj.get("pid")) is not int or obj["pid"] < 1:
        raise InstallError("更新事务的进程号无效")
    return p, root, obj


def prepare_update(install_root, archive, *, current_version, version, sha256, asset_size):
    """Prepare an authenticated artifact on the destination volume; never replace live files."""
    root = _portable_root(install_root)
    if _version(version) <= _version(current_version):
        raise InstallError("拒绝降级或重复安装")
    if (type(asset_size) is not int or not 1 <= asset_size <= _MAX_ZIP
            or not isinstance(sha256,str) or not _DIGEST.fullmatch(sha256)):
        raise InstallError("缺少可信的更新包大小或校验值")
    current = _owned_tree(root,current_version,existing=True)
    _plain(root.parent)
    p = Path(tempfile.mkdtemp(prefix=_plan_prefix(root),dir=root.parent))
    try:
        stage = p/"next"
        stage.mkdir()
        package = _extract(_absolute(archive),stage,version,sha256,asset_size)
        if package[_STORE] != current[_STORE]:
            raise InstallError("这个版本改变了本地数据库代码，请从发行页手动更新")
        runtime_bytes = sum((root / k).stat().st_size for k in current if k.startswith("app/runtime/"))
        if shutil.disk_usage(p).free < runtime_bytes + 32 * 1024 * 1024:
            raise InstallError("同一磁盘的剩余空间不足")
        for name in sorted(current):
            if name.startswith("app/runtime/"):
                src = _plain(root/name)
                dst = p/"runner"/name.removeprefix("app/runtime/")
                dst.parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(src,dst)
                if not hmac.compare_digest(_hash(dst),current[name]):
                    raise InstallError("本机更新组件发生变化")
        shutil.copyfile(_plain(Path(__file__).absolute()),p/"runner"/"ccc_update_apply.py")
        _atomic(p/"plan.json",{"type":"CCC install v1","root":str(root),
                               "before":current_version,"after":version,"pid":os.getpid(),
                               "before_manifest":_hash(root/_MANIFEST),
                               "after_manifest":_hash(stage/_MANIFEST)})
        return p
    except (OSError, ValueError, BadZipFile, RuntimeError) as exc:
        # p is a private, newly created sibling; only delete it on pre-handoff error.
        _plain(p)
        if p.parent == root.parent and p.name.startswith(_plan_prefix(root)):
            shutil.rmtree(p)
        if isinstance(exc,InstallError):
            raise
        raise InstallError("无法准备便携更新包") from exc


def _marker(plan, key):
    return _lstat(plan/key) is not None


def _kernel():
    import ctypes as c
    from ctypes import wintypes as w
    k = c.WinDLL("kernel32",use_last_error=True)
    for name, result, args in (
        ("CreateMutexW",w.HANDLE,[w.LPVOID,w.BOOL,w.LPCWSTR]),
        ("OpenMutexW",w.HANDLE,[w.DWORD,w.BOOL,w.LPCWSTR]),
        ("OpenProcess",w.HANDLE,[w.DWORD,w.BOOL,w.DWORD]),
        ("WaitForSingleObject",w.DWORD,[w.HANDLE,w.DWORD]),
        ("CloseHandle",w.BOOL,[w.HANDLE]),
    ):
        function = getattr(k,name)
        function.argtypes = args
        function.restype = result
    return c, k


def _mutex_exists(name):
    if os.name != "nt":
        return False
    c,k = _kernel()
    c.set_last_error(0)
    handle=k.OpenMutexW(0x100000,False,name)
    if handle:
        k.CloseHandle(handle)
        return True
    error=c.get_last_error()
    if error == 2:
        return False
    # Access denied is never interpreted as a free app.
    return True


def update_in_progress():
    return _mutex_exists(_UPDATE_MUTEX)


@contextmanager
def _exclusive_update():
    c,k = _kernel()
    c.set_last_error(0)
    handle=k.CreateMutexW(None,False,_UPDATE_MUTEX)
    existed=c.get_last_error() == 183
    if not handle:
        raise InstallError("无法建立更新保护")
    try:
        if existed:
            raise InstallError("另一个更新正在进行")
        yield
    finally:
        k.CloseHandle(handle)


def _child_environment():
    return {k:v for k,v in os.environ.items()
            if not k.upper().startswith("PYTHON")
            and k.upper() not in ("TCL_LIBRARY","TK_LIBRARY","TCLLIBPATH")}


def _install_process(plan):
    program = _plain(plan/"runner"/"pythonw.exe")
    script = _plain(plan/"runner"/"ccc_update_apply.py")
    return subprocess.Popen([str(program),"-I","-B","-S",str(script),"--apply",str(plan)],
                            cwd=program.parent,close_fds=True,env=_child_environment(),
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def start_installer(plan, *, startup_timeout=3):
    """Start the independent hidden helper. It cannot swap until authorized and this process exits."""
    if os.name != "nt":
        raise InstallError("一键更新仅支持 Windows")
    p,_,obj=_plan(plan)
    if obj["pid"] != os.getpid() or any(_marker(p,k) for k in ("armed","canceled","authorized","result.json")):
        raise InstallError("该更新已启动或不再有效")
    proc=_install_process(p)
    end=time.monotonic()+startup_timeout
    while time.monotonic()<end and proc.poll() is None:
        if _marker(p,"armed"):
            return proc
        time.sleep(.045)
    cancel_install(p)
    raise InstallError("无法确认后台安装助手已就绪，原程序未更改")


def cancel_install(plan):
    p,_,obj=_plan(plan)
    if obj["pid"] != os.getpid() or _marker(p,"authorized"):
        return False
    if not _marker(p,"canceled"):
        _atomic(p/"canceled",{"pid":os.getpid()})
    return True


def authorize_exit(plan):
    p,_,obj=_plan(plan)
    if obj["pid"] != os.getpid() or not _marker(p,"armed") or any(_marker(p,k) for k in ("canceled","authorized","result.json")):
        raise InstallError("更新助手没有等待本次安全退出")
    _atomic(p/"authorized",{"pid":os.getpid()})


def _parent_exited(plan,pid):
    """Hold the real original process handle until it has both committed to exit and exited."""
    c,k = _kernel()
    handle=k.OpenProcess(0x100000,False,pid)
    if not handle:
        raise InstallError("找不到原 CCC 进程，未触碰应用文件")
    try:
        _atomic(plan/"armed",{"pid":pid})
        end=time.monotonic()+_PARENT_TIMEOUT
        while time.monotonic()<end:
            if _marker(plan,"canceled"):
                return False
            result=k.WaitForSingleObject(handle,100)
            if result == 0:
                if not _marker(plan,"authorized"):
                    raise InstallError("原 CCC 未通过安全关停，未安装")
                authorized=_json(plan/"authorized",256)
                if not isinstance(authorized,dict) or authorized.get("pid") != pid:
                    raise InstallError("无法确认原 CCC 安全退出")
                return True
            if result != 258:
                raise InstallError("无法确认原 CCC 已完全退出")
        raise InstallError("等待原 CCC 退出超时，未安装")
    finally:
        k.CloseHandle(handle)


def _launch_portable(root, plan=None):
    runtime=_plain(root/"app"/"runtime"/"pythonw.exe")
    entry=_plain(root/"app"/"CCC.pyw")
    args=[str(runtime),"-E","-B",str(entry),"--tray","--background-upgrade"]
    if plan is not None:
        args.extend(("--ccc-update-plan",str(plan)))
    return subprocess.Popen(args,cwd=entry.parent,close_fds=True,env=_child_environment(),
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)


def await_startup_commit(plan_arg, install_root, current_version):
    """From the new CCC, after startup checks and before the scheduling worker starts."""
    p, root, obj=_plan(plan_arg)
    actual=_portable_root(install_root)
    if (_path_key(actual) != _path_key(root) or obj["after"] != current_version
            or not update_in_progress() or not _marker(p,"booting")
            or _marker(p,"ready") or _marker(p,"committed")):
        raise InstallError("无法确认本次更新启动来源")
    if not hmac.compare_digest(_hash(root/_MANIFEST),obj["after_manifest"]):
        raise InstallError("新版安装指纹不匹配")
    _atomic(p/"ready",{"pid":os.getpid(),"version":current_version})
    end=time.monotonic()+_BOOT_TIMEOUT
    while time.monotonic()<end:
        if _marker(p,"committed"):
            committed=_json(p/"committed",1024)
            if committed=={"pid":os.getpid(),"version":current_version}:
                return
            raise InstallError("更新启动确认不匹配")
        if not update_in_progress():
            break
        time.sleep(.06)
    raise InstallError("未收到更新助手的启动确认")


def _wait_ready(plan, child, version, timeout):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if child.poll() is not None:
            raise InstallError("新版 CCC 启动失败")
        if _marker(plan,"ready"):
            expected={"pid":child.pid,"version":version}
            if _json(plan/"ready",1024) != expected:
                raise InstallError("收到不匹配的新版启动确认")
            _atomic(plan/"committed",expected)
            return
        time.sleep(.06)
    raise InstallError("新版 CCC 启动确认超时")


def _stop_child(child):
    if child is None or child.poll() is not None:
        return
    # Never stop by PID, image name, or any process we didn't start.
    child.terminate()
    try:
        child.wait(timeout=8)
    except subprocess.TimeoutExpired as exc:
        raise InstallError("未能确认新版 CCC 已退出，保留原版备份，不强行覆盖") from exc


def _move(src,dst):
    deadline=time.monotonic()+4
    while True:
        _plain(src)
        _plain(dst,missing=True)
        if _lstat(dst) is not None:
            raise InstallError("更新目标已有其他文件，未覆盖")
        try:
            src.rename(dst)
            return
        except OSError as exc:
            # CCC.exe wrapper releases its handle shortly after Python exits.
            if getattr(exc,"winerror",None) not in (5,32,33) or time.monotonic()>=deadline:
                raise
            time.sleep(.1)


def _activate(plan, root, obj, *, launch=_launch_portable, timeout=_BOOT_TIMEOUT, recheck=None):
    """Activate after the verified old process exited; restore within the same volume on failure."""
    _portable_root(root)
    stage, backup, rejected=plan/"next",plan/"previous",plan/"rejected"
    if (not hmac.compare_digest(_hash(root/_MANIFEST),obj["before_manifest"])
            or not hmac.compare_digest(_hash(stage/_MANIFEST),obj["after_manifest"])):
        raise InstallError("安装文件在准备后发生变化")
    before=_owned_tree(root,obj["before"],existing=True)
    after=_owned_tree(stage,obj["after"])
    if before[_STORE] != after[_STORE]:
        raise InstallError("本地数据库代码不兼容回滚，请手动更新")
    if recheck is not None:
        recheck()
    _move(root,backup)
    installed=False
    child=None
    try:
        _move(stage,root)
        installed=True
        _atomic(plan/"booting",{"version":obj["after"]})
        child=launch(root,plan)
        _wait_ready(plan,child,obj["after"],timeout)
    except Exception as exc:
        if _marker(plan,"committed"):
            # After ACK the worker may have started: never kill it or restore anything.
            return
        _stop_child(child)
        if installed:
            _move(root,rejected)
        _move(backup,root)
        if isinstance(exc,InstallError):
            raise
        raise InstallError("无法启动新版本，原版已恢复") from exc


def _result(plan,obj,state,message):
    _atomic(plan/"result.json",{"state":state,"version":obj["after"],"message":message})


def read_install_result(install_root):
    """Read a bounded, per-install sibling status without touching the app data folder."""
    try:
        root=_absolute(install_root)
        _plain(root.parent)
        paths=sorted(root.parent.glob(_plan_prefix(root)+"*"),key=lambda p:getattr(_lstat(p),"st_mtime_ns",0))
        best=None
        for p in paths[-40:]:
            try:
                pp,r,obj=_plan(p)
                if _path_key(r)!=_path_key(root):
                    continue
                marker=pp/"result.json"
                if not _marker(pp,"result.json"):
                    if not _marker(pp,"committed"):
                        continue
                    marker=pp/"committed"
                    result={"state":"installed","version":obj["after"],"message":"已安装并启动新版 CCC"}
                else:
                    result=_json(marker,4096)
                if (not isinstance(result,dict) or result.get("state") not in ("installed","failed","canceled")
                        or result.get("version") != obj["after"] or not isinstance(result.get("message"),str)):
                    continue
                stamp=_plain(marker).stat().st_mtime_ns
                if best is None or stamp>best[0]:
                    best=(stamp,result)
            except (OSError, InstallError):
                continue
        return best[1] if best else None
    except (OSError, InstallError):
        return None


def _apply(plan):
    p,root,obj=_plan(plan)
    old_exited=False
    try:
        with _exclusive_update():
            if not _parent_exited(p,obj["pid"]):
                _result(p,obj,"canceled","未通过关停检查，已取消更新")
                return 1
            old_exited=True
            def stopped():
                if _mutex_exists(_APP_MUTEX):
                    raise InstallError("检测到另一 CCC 已启动，未覆盖程序文件")
            stopped()
            _activate(p,root,obj,recheck=stopped)
            _result(p,obj,"installed","已安装并启动新版 CCC")
            return 0
    except (OSError, InstallError, subprocess.SubprocessError) as exc:
        if not _marker(p,"committed"):
            message = str(exc) if isinstance(exc,InstallError) else "本机更新发生文件错误，请检查安装目录"
            try:
                _result(p,obj,"failed",message)
            except (OSError,InstallError):
                pass
            # A rollback may itself have been blocked (e.g. file locked). Never start unknown files.
            try:
                if (old_exited and not _mutex_exists(_APP_MUTEX) and _lstat(root) is not None
                        and hmac.compare_digest(_hash(root/_MANIFEST),obj["before_manifest"])):
                    _launch_portable(root)
            except (OSError,InstallError,subprocess.SubprocessError):
                pass
        return 1


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--apply":
        sys.exit(_apply(sys.argv[2]))
    sys.exit(2)
