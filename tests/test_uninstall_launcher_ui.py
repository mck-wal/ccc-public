"""Launch the real batch entrypoint with a harmless PS probe on an inactive desktop."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


@unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI")=="1","explicit isolated Windows desktop only")
class UninstallEntry(unittest.TestCase):
    def test_cmd_enters_expected_script_without_frontmost_window(self):
        from run_windows_isolated import assert_isolated
        assert_isolated(os.environ["CCC_TEST_DESKTOP"])
        with tempfile.TemporaryDirectory(prefix="CCC launcher ") as d:
            d=Path(d)
            shutil.copyfile(Path(__file__).resolve().parents[1]/"packaging/Uninstall-CCC.cmd",d/"Uninstall-CCC.cmd")
            (d/"Uninstall-CCC.ps1").write_text(
                "param([switch]$InteractiveShell)\nif (!$InteractiveShell) {exit 2}\n"
                "[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'proof.txt'),'ok')\nexit 0",encoding="ascii")
            subprocess.run([str(Path(os.environ["SystemRoot"])/"System32/cmd.exe"),"/D","/C","Uninstall-CCC.cmd"],
                           cwd=d,check=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(150):
                if (d/"proof.txt").exists(): break
                time.sleep(.1)
            self.assertEqual((d/"proof.txt").read_text(),"ok")
            assert_isolated(os.environ["CCC_TEST_DESKTOP"])
