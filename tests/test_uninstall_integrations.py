"""Real Windows temporary accounts/paths are never touched by this suite."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from ccc import uninstall_integrations as u


class Integrations(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.folder = self.base/"CodexControlCenter"
        self.folder.mkdir()
        self.root = self.base/"CCC-1.0.0-win64"
        self.root.mkdir()

    def sample_hook(self):
        cmd = f'"{self.root / "app/runtime/python.exe"}" -I -B "{self.root / "app/ccc/wrap_hook.py"}"'
        own = {"hooks":[{"type":"command","command":cmd,"timeout":3}]}
        other = {"matcher":"unrelated","hooks":[{"type":"command","command":"keep","timeout":99}]}
        return own, other

    def test_hook_dry_run_exact_scope_and_backup_preserved(self):
        own, other = self.sample_hook()
        f = self.base/"hooks.json"
        backup = self.base/"hooks.before-ccc-1.json"
        backup.write_bytes(b"external")
        content = json.dumps({"hooks":{"PostToolUse":[other,own],"other":[123]}, "x":"保留"}, ensure_ascii=False).encode()
        f.write_bytes(content)
        u.hook(f,self.root,False)
        self.assertEqual(f.read_bytes(),content)
        u.hook(f,self.root,True)
        self.assertEqual(json.loads(f.read_bytes()),{"hooks":{"PostToolUse":[other],"other":[123]}, "x":"保留"})
        self.assertEqual(backup.read_bytes(),b"external")
        self.assertEqual(sorted(self.base.glob(".ccc-*")),[])

    def test_hook_duplicate_foreign_and_malformed(self):
        own, other = self.sample_hook()
        f = self.base/"hooks.json"
        for entries in ([other], [own,own], [dict(own,matcher="foreign")]):
            b=json.dumps({"hooks":{"PostToolUse":entries}}).encode()
            f.write_bytes(b)
            u.hook(f,self.root,True)
            self.assertEqual(f.read_bytes(),b)
        for b in (b"{",b'{"hooks":{},"hooks":{}}'):
            f.write_bytes(b)
            with self.assertRaises(ValueError): u.hook(f,self.root,True)
            self.assertEqual(f.read_bytes(),b)

    def test_startup_exact_self_only(self):
        import subprocess
        cmd = subprocess.list2cmdline([str(self.root/"app/runtime/pythonw.exe"),"-B",str(self.root/"app/CCC.pyw"),"--tray"])
        self.assertTrue(u.reg_action((cmd,u.winreg.REG_SZ), self.root))
        self.assertFalse(u.reg_action((cmd,u.winreg.REG_EXPAND_SZ),self.root))
        self.assertFalse(u.reg_action((cmd,u.winreg.REG_SZ),self.root/"another"))
        self.assertFalse(u.reg_action((cmd+" some_arg",u.winreg.REG_SZ),self.root))

    def test_keep_purge_and_unknown(self):
        db = self.folder/"ccc.sqlite3"
        with sqlite3.connect(db) as c:
            c.executescript("CREATE TABLE cfg(k,v); CREATE TABLE jobs(id, thread_id, prompt, kind);")
        c.close()
        backup = self.folder/"ccc.sqlite3.before-v048-resume-2.sqlite3"
        backup.write_bytes(db.read_bytes())
        (self.folder/"ccc.sqlite3-wal").write_bytes(b"sidecar")
        radar = self.folder/"reset_radar.json"
        radar.write_text('{"events":[],"observations":{},"sources":{}}')
        ladder = self.folder/"model-ladder-v1.json"
        ladder.write_text(json.dumps({"version": 1, "tracks":
            {k:{"source":k,"rows":[{}]} for k in ("epoch_mirrorcode","epoch_gpqa","epoch_eci")}}))
        for src in ("arena_writing","arena_vision"):
            arena = self.folder/f"model-ladder-v1-{src}.json"
            arena.write_text(json.dumps({"version":1,"tracks":{src:{"source":src,"rows":[{}]}}}))
        foreign = self.folder/"personal.txt"; foreign.write_text("do not delete")
        external = self.base/"external.sqlite3";external.write_bytes(db.read_bytes())
        subdir = self.folder/"my exports";subdir.mkdir()
        (subdir/"x").write_bytes(b"my file")
        before = {p.name for p in self.folder.iterdir()}
        u.user_data(self.folder,False)
        self.assertEqual({p.name for p in self.folder.iterdir()},before)
        u.user_data(self.folder,True)
        self.assertEqual({p.name for p in self.folder.iterdir()},{"personal.txt","my exports"})
        self.assertEqual(foreign.read_text(),"do not delete")
        self.assertEqual((subdir/"x").read_bytes(),b"my file")
        self.assertTrue(external.is_file())

    def test_wrong_data_content_stays(self):
        (self.folder/"ccc.sqlite3").write_bytes(b"foreign")
        (self.folder/"ccc.sqlite3-wal").write_bytes(b"foreign")
        (self.folder/"reset_radar.json").write_bytes(b"{}")
        u.user_data(self.folder,True)
        (self.folder/"model-ladder-v1.json").write_text('{"version":1,"tracks":{}}')
        u.user_data(self.folder,True)
        self.assertEqual(len(list(self.folder.iterdir())),4)
        with self.assertRaises(ValueError): u.safe(self.base/".."/"outside")

    @unittest.skipUnless(os.name=="nt","junction test uses the Windows API")
    def test_junction_outside_never_followed(self):
        import _winapi
        external = self.base/"unrelated";external.mkdir()
        sentinel=external/"reset_radar.json";sentinel.write_text('{"events":[],"observations":{},"sources":{}}')
        link = self.folder/"foreign"
        _winapi.CreateJunction(str(external),str(link))
        try:
            with self.assertRaises(ValueError): u.safe(link/"reset_radar.json")
            u.user_data(self.folder,True)
            self.assertTrue(sentinel.exists())
        finally:
            link.rmdir()


if __name__ == "__main__":
    unittest.main()
