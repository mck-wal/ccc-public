"""Rebuild a CCC Windows portable release using a verified prior portable ZIP."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_relative(name):
    p = PurePosixPath(name)
    return (
        not p.is_absolute()
        and bool(p.parts)
        and name == "/".join(p.parts)
        and not any(part in ("..", ".") or ":" in part or "\\" in part for part in p.parts)
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("sha256", help="Known SHA-256 of the prior ZIP release")
    p.add_argument("destination", type=Path)
    p.add_argument("--tk-archive", type=Path,
                   help="Verified Python.org 3.14.11 AMD64 ZIP with upstream Tcl/Tk 9.0.5")
    args = p.parse_args()
    root = Path(__file__).resolve().parents[1]
    checksum = args.sha256.lower()
    if not re.fullmatch("[0-9a-f]{64}", checksum) or digest(args.base.read_bytes()) != checksum:
        p.error("Prior ZIP checksum mismatch")
    version_doc = (root / "ccc/__init__.py").read_text(encoding="utf-8")
    version = re.search(r'__version__\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', version_doc)
    if not version:
        p.error("Could not identify the CCC source version")
    version = version.group(1)
    prefix = f"CCC-{version}-win64/"
    out_file = args.destination.resolve()
    if out_file == args.base.resolve():
        p.error("Destination may not overwrite the previous ZIP")
    with ZipFile(args.base) as old:
        if old.testzip() is not None:
            p.error("Prior ZIP has a corrupt member")
        payload = {}
        for member in old.infolist():
            old_root, sep, name = member.filename.partition("/")
            if not sep or not re.fullmatch(r"CCC-[0-9]+\.[0-9]+\.[0-9]+-win64", old_root):
                p.error("Unexpected prior ZIP layout")
            if member.is_dir():
                continue
            if not safe_relative(name) or name.casefold() in {n.casefold() for n in payload}:
                p.error(f"Unsafe or duplicate prior ZIP member {name}")
            if name.startswith(("app/ccc/", "app/assets/")) or name in {
                "ccc-package-manifest.json", "Uninstall-CCC.cmd", "Uninstall-CCC.ps1"
            }:
                continue
            if name.lower().endswith((".sqlite3", ".sqlite3-wal", ".sqlite3-shm")):
                p.error("Refusing a release that contains a database")
            value = old.read(member)
            if name == "开始使用.txt":
                value = value.replace(old_root[4:-6].encode("ascii"), version.encode("ascii"))
                if b"Uninstall-CCC.cmd" not in value:
                    value += ("\r\n\r\n卸载：先退出 CCC，再双击 Uninstall-CCC.cmd。"
                              "默认保留历史；如需同时清除本用户的 CCC 数据，请在预览后单独确认。\r\n").encode("utf-8")
            payload[name] = value
    if args.tk_archive is not None:
        # Official Windows release manifest for CPython 3.14.11, pinned by
        # SHA-256. Only swap the same-ABI Tcl/Tk matched pair, not the Python,
        # OpenSSL, SQLite or private data. Tcl/Tk 9 embeds its library scripts.
        official = "3cc72b5a42e613a1927f9fcf8c595760164fb488ec86db37bda4d6c6f0e75d6e"
        if digest(args.tk_archive.read_bytes()) != official:
            p.error("Official Python 3.14.11 x64 Tcl/Tk input mismatch")
        pair = ("DLLs/tcl90.dll", "DLLs/tcl9tk90.dll")
        with ZipFile(args.tk_archive) as newer:
            for source in pair:
                target = "app/runtime/" + source
                if target not in payload or newer.namelist().count(source) != 1:
                    p.error(f"Expected Tcl/Tk runtime member {source} missing")
                data = newer.read(source)
                if not data.startswith(b"MZ"):
                    p.error(f"Official runtime member is not a Windows DLL: {source}")
                payload[target] = data
    indexed = subprocess.check_output(["git", "ls-files", "-z", "--", "CCC.pyw", "ccc", "assets/ccc.ico"], cwd=root)
    app_files = {x for x in indexed.decode("utf-8").split("\x00") if x}
    app_files.add("ccc/uninstall_integrations.py")
    for name in sorted(app_files):
        if not safe_relative(name):
            p.error(f"Unsafe application path {name}")
        if not name.endswith((".py", ".pyw", ".ico", ".png", ".svg", ".md", ".txt", ".json")):
            p.error(f"Unexpected application member {name}")
        src = root / name
        if src.is_symlink() or not src.resolve().is_relative_to(root):
            p.error(f"Application file outside checkout {name}")
        payload["app/" + name] = src.read_bytes()
    for name in ("Uninstall-CCC.cmd", "Uninstall-CCC.ps1"):
        payload[name] = (root / "packaging" / name).read_bytes()
    if not {"CCC.exe", "app/runtime/pythonw.exe", "app/ccc/__init__.py"} <= payload.keys():
        p.error("Prior ZIP is missing the Windows launcher/runtime")
    manifest = {
        "product": "CodexControlCenter",
        "format": 1,
        "version": version,
        "files": {name: digest(value) for name, value in sorted(payload.items())},
    }
    payload["ccc-package-manifest.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if out_file.exists():
        p.error("Destination already exists")
    with ZipFile(out_file, "x", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for name, value in sorted(payload.items()):
            z.writestr(prefix + name, value)
    with ZipFile(out_file) as z:
        assert z.testzip() is None
        assert set(z.namelist()) == {prefix + name for name in payload}
        for name, wanted in manifest["files"].items():
            assert digest(z.read(prefix + name)) == wanted, name
    print(digest(out_file.read_bytes()), out_file.stat().st_size, out_file.name)


if __name__ == "__main__":
    main()
