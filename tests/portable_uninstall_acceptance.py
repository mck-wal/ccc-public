"""Manual acceptance: Windows retail portable ZIP, disposable packages and fixture integrations.

All external targets (known folders, startup and mutex) are replaced only in
the temporary fixture copies. The user flow, manifest, bundled Python runtime,
hook filtering, DB validation and exact-file deletion run as shipped.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile


def main(package):
    assert os.name=="nt"
    with tempfile.TemporaryDirectory(prefix="ccc-uninstall-accept-") as td:
        base=Path(td).resolve(strict=True)
        for mode in ("keep","purge"):
            dest=base/mode;dest.mkdir()
            with zipfile.ZipFile(package) as z:
                for n in z.namelist():
                    p=(dest/n).resolve()
                    assert p.is_relative_to(dest) and not n.startswith('/') and '\\' not in n
                z.extractall(dest)
            root=next(dest.glob("CCC-*-win64"))
            mf=root/"ccc-package-manifest.json"
            data=json.loads(mf.read_bytes())
            h=lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
            assert all(h(root/n)==sha for n,sha in data["files"].items())
            user=dest/"fixture-user"/"CodexControlCenter"; user.mkdir(parents=True)
            c=sqlite3.connect(user/"ccc.sqlite3")
            c.executescript("create table jobs(id,thread_id,prompt,kind);create table cfg(k,v)")
            c.close()
            cfg=dest/"fixture-codex";cfg.mkdir()
            own={"hooks":[{"type":"command","command":f'"{root/"app/runtime/python.exe"}" -I -B "{root/"app/ccc/wrap_hook.py"}"',"timeout":3}]}
            foreign={"hooks":[{"type":"command","command":"foreign","timeout":3}]}
            (cfg/"hooks.json").write_text(json.dumps({"hooks":{"PostToolUse":[own,foreign]}}))
            foreign_file=user/"someones-notes.txt";foreign_file.write_bytes(b"keep")
            foreign_prog=root/"my notes.txt";foreign_prog.write_bytes(b"keep")
            helper=root/"app/ccc/uninstall_integrations.py"
            # Substitute external test fixtures only; no real registry/account/hook path is used.
            s=helper.read_text(encoding="utf-8")
            anchor='    raise SystemExit(main())'
            assert s.count(anchor)==1
            s=s.replace(anchor,"    local_folder = lambda: Path(os.environ['CCC_FIXTURE_DATA'])\n    startup = lambda root,apply: 'fixture isolated'\n"+anchor)
            helper.write_text(s,encoding="utf-8")
            script=root/"Uninstall-CCC.ps1"
            s=script.read_text(encoding="utf-8-sig").replace(r"Local\CCC.ControlCenter.v01",r"Local\CCC.Uninstall.Test."+str(uuid.uuid4()))
            start=s.index("    $folders=@('DesktopDirectory'")
            s=s[:start]+"    $folders=@($env:CCC_FIXTURE_LINKS)"+s[s.index("\n",start):]
            script.write_text(s,encoding="utf-8-sig")
            for name in ("Uninstall-CCC.ps1","app/ccc/uninstall_integrations.py"):
                data["files"][name]=h(root/name)
            mf.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
            links=dest/"links";links.mkdir()
            env={**os.environ,"CCC_FIXTURE_DATA":str(user),"CCC_FIXTURE_LINKS":str(links),"CODEX_HOME":str(cfg)}
            ps=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
            def run(args, stdin):
                p=subprocess.run([str(ps),"-NoProfile","-File",str(script),*args],input=stdin,capture_output=True,timeout=180,env=env)
                if p.returncode:
                    raise AssertionError(repr((p.stdout+p.stderr)[-2500:]))
                return p.stdout
            run(["-Preview"],b"")
            assert (root/"CCC.exe").is_file() and (user/"ccc.sqlite3").is_file()
            assert json.loads((cfg/"hooks.json").read_bytes())["hooks"]["PostToolUse"]==[own,foreign]
            if mode=="purge":
                run([],b"2\nNO\n")
                assert (root/"CCC.exe").is_file() and (user/"ccc.sqlite3").is_file()
            run([],b"1\n" if mode=="keep" else b"2\nDELETE CCC DATA\n")
            assert list(root.iterdir())==[foreign_prog] and foreign_prog.read_bytes()==b"keep"
            assert (user/"ccc.sqlite3").exists()==(mode=="keep") and foreign_file.read_bytes()==b"keep"
            assert json.loads((cfg/"hooks.json").read_bytes())["hooks"]["PostToolUse"]==[foreign]
            print(mode, "PASS", len(data["files"]), "verified-program-files; foreign files + foreign hook retained")


if __name__=="__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
