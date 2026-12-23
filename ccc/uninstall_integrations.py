"""Verified portable uninstall: only CCC-owned integrations and recognized local data.

Invoked by Uninstall-CCC.ps1 under its process-wide maintenance guard. Preview
is side-effect free. No home directory discovery by scanning, no recursive deletes.
"""
import ctypes
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import winreg

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "CodexControlCenter"
DATABASE = re.compile(r"ccc\.sqlite3(?:\.before-(?:v[0-9]{2,3}|v048-resume|v049-opening)(?:-[0-9]+)?\.sqlite3)?\Z")


def safe(path):
    path = Path(path)
    if not path.is_absolute() or path.drive.startswith("\\\\") or ".." in path.parts:
        raise ValueError(f"不安全的路径：{path}")
    for part in (*reversed(path.parents), path):
        try:
            st = part.lstat()
        except FileNotFoundError:
            continue
        if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"保留链接或重解析点：{part}")
    return path


def pairs(items):
    out = {}
    for key, val in items:
        if key in out:
            raise ValueError("JSON 存在重复键")
        out[key] = val
    return out


def hook(path, root, apply):
    safe(path)
    if not path.exists():
        return "未发现"
    if not path.is_file() or path.stat().st_size > 4*1024*1024:
        return "非普通配置或过大，保留"
    raw = path.read_bytes()
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=pairs)
    if not isinstance(data, dict) or not isinstance(data.get("hooks", {}), dict):
        return "未知格式，保留"
    rows = data.get("hooks", {}).get("PostToolUse", [])
    if not isinstance(rows, list):
        return "未知格式，保留"
    command = f'"{root / "app/runtime/python.exe"}" -I -B "{root / "app/ccc/wrap_hook.py"}"'
    exact = {"hooks": [{"type": "command", "command": command, "timeout": 3}]}
    matches = [i for i, row in enumerate(rows) if row == exact]
    if len(matches) != 1:
        return "没有可唯一确认属于本版的记录，保留"
    if not apply:
        return "仅删除本版的一条登记；其他 Codex 配置保留"
    rows.pop(matches[0])
    blob = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".ccc-uninstall-", dir=path.parent)
    temp = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
        if safe(path).read_bytes() != raw:
            raise ValueError("hooks.json 在预览后发生变化，未修改")
        os.replace(temp, path)
    finally:
        safe(temp).unlink(missing_ok=True)
    return "已移除本版的一条登记"


def reg_action(old, root):
    expected = subprocess.list2cmdline([str(root/"app/runtime/pythonw.exe"), "-B", str(root/"app/CCC.pyw"), "--tray"])
    return old == (expected, winreg.REG_SZ)


def startup(root, apply):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if apply else 0)) as key:
            if reg_action(winreg.QueryValueEx(key, NAME), root):
                if apply:
                    winreg.DeleteValue(key, NAME)
                return "已移除本版登记" if apply else "本版登记将移除"
            return "不是此发行目录的登记，保留"
    except FileNotFoundError:
        return "未发现"


def ccc_db(path):
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            return ({"id", "thread_id", "prompt", "kind"} <= {r[1] for r in db.execute("pragma table_info(jobs)")} and {"k","v"} <= {r[1] for r in db.execute("pragma table_info(cfg)")})
    except sqlite3.Error:
        return False


def data_plan(folder):
    safe(folder)
    if not folder.exists():
        return [], []
    if folder.name != NAME or not folder.is_dir():
        raise ValueError("用户数据目录不符")
    paths = sorted(folder.iterdir())
    found = []
    for p in paths:
        try:
            if not safe(p).is_file():
                continue
            if DATABASE.fullmatch(p.name) and ccc_db(p):
                found.append(p)
            elif p.name in ("model-ladder-v1.json","model-ladder-v1-arena_vision.json","model-ladder-v1-arena_writing.json") and p.stat().st_size < 2_000_000:
                owned_tracks = ({"epoch_mirrorcode","epoch_gpqa","epoch_eci"} if p.name=="model-ladder-v1.json"
                                else {p.stem.removeprefix("model-ladder-v1-")})
                j = json.loads(p.read_text(encoding="utf-8-sig"))
                if (isinstance(j, dict) and j.get("version") == 1
                        and isinstance(j.get("tracks"), dict)
                        and set(j["tracks"]) == owned_tracks
                        and all(isinstance(v, dict) and v.get("source") == k
                                and isinstance(v.get("rows"), list)
                                for k, v in j["tracks"].items())):
                    found.append(p)
            elif p.name in ("reset_radar.json", "reset_radar.tmp") and p.stat().st_size < 32*1024*1024:
                j = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(j, dict) and isinstance(j.get("events"), list) and isinstance(j.get("observations"), dict) and isinstance(j.get("sources"), dict):
                    found.append(p)
        except (ValueError, OSError):
            continue
    dbs = set(p.name for p in found if DATABASE.fullmatch(p.name))
    for p in paths:
        base, _, ext = p.name.rpartition("-")
        if ext in {"wal", "shm", "journal"} and base in dbs:
            try:
                if safe(p).is_file():
                    found.insert(0, p)
            except (OSError, ValueError):
                pass
    return found, [p for p in paths if p not in found]


def local_folder():
    buf = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 28, None, 0, buf) != 0 or not buf.value:
        raise OSError("无法验证当前用户 LocalAppData")
    known = safe(Path(buf.value))
    if safe(Path(os.environ.get("LOCALAPPDATA", ""))) != known:
        raise ValueError("环境变量与 Windows 用户目录不同，不自动清理数据")
    return known / NAME


def user_data(folder, purge):
    owned, skipped = data_plan(folder)
    print(f"CCC 共享数据：{folder}")
    for p in owned:
        print(f"  {p.name} ({p.stat().st_size:,} bytes)")
    for p in skipped:
        print(f"  保留：{p.name}")
    if purge:
        for p in owned:
            safe(p).unlink()
        if safe(folder).exists() and not any(folder.iterdir()):
            folder.rmdir()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("preview", "keep", "purge"):
        raise ValueError("请通过发行版根目录的卸载工具操作")
    root = safe(Path(__file__).absolute().parents[2])
    if (not re.fullmatch(r"CCC-\d+(?:\.\d+){2,3}-win64", root.name, re.I)
            or not (safe(root/"ccc-package-manifest.json")).is_file()
            or not safe(root/"CCC.exe").is_file() or any((p/".git").exists() for p in (root,*root.parents))):
        raise ValueError("不支持从源码目录或未校验的安装路径卸载")
    apply = sys.argv[1] != "preview"
    actions = (
        ("开机启动", lambda: startup(root, apply)),
        ("可选 Codex 钩子", lambda: hook(Path(os.getenv("CODEX_HOME") or Path.home()/".codex")/"hooks.json", root, apply)),
        ("用户数据", lambda: user_data(local_folder(), sys.argv[1] == "purge")),
    )
    failed = False
    for label, run in actions:
        try:
            msg = run()
            if msg:
                print(label + "：" + msg)
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(label+"：未处理，请手动核对。"+str(exc))
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
