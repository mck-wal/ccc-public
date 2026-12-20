"""Run the shipped Windows PowerShell implementation against throwaway packages only."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

PS = (Path(os.environ.get("SystemRoot", r"C:\Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe")
SCRIPT = Path(__file__).resolve().parents[1]/"packaging/Uninstall-CCC.ps1"
REQ = ("CCC.exe", "app/CCC.pyw", "app/runtime/python.exe", "app/runtime/pythonw.exe", "app/ccc/uninstall_integrations.py", "Uninstall-CCC.ps1", "Uninstall-CCC.cmd")


@unittest.skipUnless(PS.exists(),"Windows PowerShell required")
class UninstallShell(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.parent=Path(self.t.name)
        self.root=self.parent/"CCC-9.0.0-win64"
        self.root.mkdir()
        self.files={name: hashlib.sha256(name.encode()).hexdigest() for name in REQ}
        for name in REQ:
            p=self.root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(name.encode())
        self.save_manifest()

    def save_manifest(self):
        (self.root/"ccc-package-manifest.json").write_text(json.dumps({"format":1,"product":"CodexControlCenter","version":"9.0.0","files":self.files}),encoding="utf-8")

    def ps(self, command, good=True):
        p=subprocess.run([str(PS),"-NoProfile","-NonInteractive","-Command",
            ". $env:CCC_TEST_PS; $base=$env:CCC_TEST_ROOT; "+command],
            capture_output=True,env={**os.environ,"CCC_TEST_PS":str(SCRIPT),"CCC_TEST_ROOT":str(self.root)},
            timeout=45)
        if good:
            self.assertEqual(p.returncode,0,(p.stdout+p.stderr).decode(errors="replace"))
        else:
            self.assertNotEqual(p.returncode,0)

    def test_preview_then_delete_exact_files(self):
        f=self.root/"my own document.txt";f.write_text("keep")
        personal=self.root/"app/ccc/user";personal.mkdir();(personal/"x").write_text("keep")
        self.ps("$plan=Get-CccFootprint $base; if ($plan.Owned.Count -ne 8) {throw 'expected eight'}; if ($plan.Retained.Count -ne 2) {throw 'two unowned'}")
        self.assertTrue(all((self.root/p).is_file() for p in REQ))
        self.ps("$plan=Get-CccFootprint $base; Remove-CccFootprint $plan")
        self.assertEqual(f.read_text(),"keep")
        self.assertEqual((personal/"x").read_text(),"keep")
        self.assertFalse(any((self.root/p).exists() for p in REQ))

    def test_entire_clean_package_removed(self):
        self.ps("Remove-CccFootprint (Get-CccFootprint $base)")
        self.assertFalse(self.root.exists())

    def test_checkout_traversal_and_tampering(self):
        g=self.parent/".git";g.mkdir()
        self.ps("Get-CccFootprint $base",False);g.rmdir()
        self.files["app/ccc/../safe.txt"]="1"*64;self.save_manifest()
        self.ps("Get-CccFootprint $base",False)
        del self.files["app/ccc/../safe.txt"];self.save_manifest()
        (self.root/"app/runtime/python.exe").write_bytes(b"not the release")
        self.ps("Get-CccFootprint $base",False)
        self.assertTrue((self.root/"CCC.exe").is_file())

    def test_foreign_shortcut_preserved_and_own_selected(self):
        shortcuts=self.parent/"links";shortcuts.mkdir()
        self.ps("$dir=Join-Path ([IO.Path]::GetDirectoryName($base)) 'links'; $ws=New-Object -ComObject WScript.Shell; "
                "$s=$ws.CreateShortcut((Join-Path $dir 'CCC.lnk')); $s.TargetPath=(Join-Path $base 'CCC.exe'); $s.Save(); "
                "$s=$ws.CreateShortcut((Join-Path $dir 'CodexControlCenter.lnk')); $s.TargetPath=($env:SystemRoot+'\\explorer.exe'); $s.Save(); "
                "$found=@(Get-CccLinks $base @($dir)); if ($found.Count -ne 1 -or [IO.Path]::GetFileName($found[0].Path) -ne 'CCC.lnk') {throw 'wrong links'}")
        self.assertEqual(len(list(shortcuts.glob('*.lnk'))),2)


    def test_launcher_observes_host_execution_policy_and_explains_failure(self):
        launcher=(SCRIPT.parent/"Uninstall-CCC.cmd").read_text(encoding="utf-8")
        command=next(x for x in launcher.splitlines() if " -Command " in x).split(' -Command "',1)[1].removesuffix('"')
        f=self.parent/"CCC & policy fixture.ps1"
        f.write_text("param([switch]$InteractiveShell)\nif (!$InteractiveShell) {exit 2}; Write-Output 'FIXTURE_OK';exit 0",encoding="utf-8")
        # A hidden child console and a harmless fixture. Never starts the real uninstaller.
        env={**os.environ,"CCC_UNINSTALL_ENTRY":str(f)}
        def invoke(flags):
            return subprocess.run([str(PS),"-NoProfile",*flags,"-Command",command],env=env,
                                  input=b"\n",capture_output=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        good=invoke([])
        if good.returncode==0: self.assertIn(b"FIXTURE_OK",good.stdout)
        else: self.assertIn(b"CCC uninstall did not run:",good.stdout)
        restricted=invoke(["-ExecutionPolicy","Restricted"])  # stricter for this test process only
        if restricted.returncode==0:
            self.skipTest("Policy above Process scope supersedes test Restriction")
        self.assertIn(b"CCC uninstall did not run:",restricted.stdout)


if __name__=='__main__':
    unittest.main()
