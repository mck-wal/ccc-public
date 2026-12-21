import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings
from zipfile import ZipFile, ZipInfo

from ccc import update_install as install


def sha(data):
    return hashlib.sha256(data).hexdigest()


def payload(version):
    data = {name: name.encode("ascii") for name in install._REQUIRED}
    data.update({"app/CCC.pyw":b"# new" if version=="0.52.27" else b"# old",
                 "开始使用.txt":b"test"})
    return data


def package_manifest(files, version):
    return json.dumps({"product":"CodexControlCenter","format":1,"version":version,
                       "files":{name:sha(content) for name,content in files.items()}},
                      ensure_ascii=False).encode("utf-8")


class UpdateInstallTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name)
        self.root = self.base/"CCC-0.52.26-win64"
        self.root.mkdir()
        self.data = self.base/"User-data"
        self.data.mkdir()
        (self.data/"ccc.sqlite3").write_bytes(b"keep user data")
        data=payload("0.52.26")
        for name,content in data.items():
            p=self.root/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_bytes(content)
        (self.root/install._MANIFEST).write_bytes(package_manifest(data,"0.52.26"))
        self.zip=self.base/"current.zip"

    def _package(self, *, change_store=False, extra=None):
        data=payload("0.52.27")
        if change_store:
            data[install._STORE]=b"new DB code"
        with ZipFile(self.zip,"w") as z:
            for name,content in data.items():
                z.writestr("CCC-0.52.27-win64/"+name,content)
            z.writestr("CCC-0.52.27-win64/"+install._MANIFEST,package_manifest(data,"0.52.27"))
            if extra:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore",UserWarning)
                    z.writestr(extra,b"bad")

    def _prepare(self, **kwargs):
        args={"current_version":"0.52.26","version":"0.52.27",
              "sha256":sha(self.zip.read_bytes()),"asset_size":self.zip.stat().st_size}
        args.update(kwargs)
        return install.prepare_update(self.root,self.zip,**args)

    def _state(self):
        self.assertEqual((self.data/"ccc.sqlite3").read_bytes(),b"keep user data")
        self.assertEqual((self.root/"app"/"CCC.pyw").read_bytes(),b"# old")

    def test_make_stage_and_atomic_switch_only_after_ack(self):
        self._package()
        self.assertTrue(install.portable_install(self.root,"0.52.26"))
        p=self._prepare()
        self._state()
        p,root,obj=install._plan(p)
        self.assertEqual(p.parent,root.parent)
        self.assertTrue((p/"runner"/"pythonw.exe").exists())
        child=Mock(pid=511,poll=Mock(return_value=None))
        def startup(new_root,nonce):
            self.assertEqual((new_root/"app"/"CCC.pyw").read_bytes(),b"# new")
            self.assertTrue((p/"previous"/"CCC.exe").exists())
            self.assertFalse((p/"committed").exists())
            install._atomic(nonce/"ready",{"pid":child.pid,"version":"0.52.27"})
            return child
        install._activate(p,root,obj,launch=startup)
        self.assertTrue((p/"committed").exists())
        self.assertTrue(install.portable_install(self.root,"0.52.27"))
        self.assertEqual((self.data/"ccc.sqlite3").read_bytes(),b"keep user data")
        self.assertEqual((p/"previous"/"app"/"CCC.pyw").read_bytes(),b"# old")

    def test_rolls_back_if_new_does_not_ack_and_does_not_touch_data(self):
        self._package()
        p=self._prepare()
        p,root,obj=install._plan(p)
        child=Mock(pid=511,poll=Mock(return_value=None))
        with self.assertRaises(install.InstallError):
            install._activate(p,root,obj,launch=lambda *_:child,timeout=0)
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=8)
        self._state()
        self.assertFalse((p/"committed").exists())
        self.assertTrue((p/"rejected"/"CCC.exe").exists())

    def test_failed_second_rename_restores_original_location(self):
        self._package()
        p=self._prepare()
        p,root,obj=install._plan(p)
        move=install._move
        def fails_on_stage(src,dst):
            if src == p/"next":
                raise PermissionError("simulated sharing violation")
            move(src,dst)
        with patch.object(install,"_move",side_effect=fails_on_stage):
            with self.assertRaises(install.InstallError):
                install._activate(p,root,obj,launch=Mock())
        self._state()

    def test_declines_modified_or_unknown_portable_files(self):
        self._package()
        extra=self.root/"my-work.txt"
        extra.write_text("preserve",encoding="utf-8")
        with self.assertRaises(install.InstallError):
            self._prepare()
        self.assertEqual(extra.read_text(encoding="utf-8"),"preserve")
        extra.unlink()
        (self.root/"CCC.exe").write_bytes(b"modified")
        with self.assertRaises(install.InstallError):
            self._prepare()
        self.assertEqual((self.root/"CCC.exe").read_bytes(),b"modified")

    def test_never_accepts_source_checkout_or_changed_db_engine(self):
        self._package(change_store=True)
        with self.assertRaises(install.InstallError):
            self._prepare()
        (self.base/".git").mkdir()
        self.assertFalse(install.portable_install(self.root,"0.52.26"))
        with self.assertRaises(install.InstallError):
            self._prepare()
        self._state()

    def test_rejects_archive_wrong_size_checksum_or_downgrade(self):
        self._package()
        for kwargs in ({"asset_size":self.zip.stat().st_size+1},{"sha256":"0"*64},{"version":"0.52.25"}):
            with self.subTest(kwargs=kwargs),self.assertRaises(install.InstallError):
                self._prepare(**kwargs)
        self._state()

    def test_rejects_win_path_aliases_traversal_and_special_entries(self):
        sym=ZipInfo("CCC-0.52.27-win64/app/runtime/symlink")
        sym.create_system=3
        sym.external_attr=(stat.S_IFLNK|0o777)<<16
        junction=ZipInfo("CCC-0.52.27-win64/app/runtime/reparse")
        junction.external_attr=0x400
        bad=("CCC-0.52.27-win64/app/runtime/../../outside",
             "CCC-0.52.27-win64/app/runtime/aux.txt",
             "CCC-0.52.27-win64/app/runtime/COM¹.txt",
             "CCC-0.52.27-win64/app/runtime/New Name.",
             "CCC-0.52.27-win64/app/runtime/back\\slash",
             "CCC-0.52.27-win64/app/runtime/aaa:bbb",
             "CCC-0.52.27-win64/app/runtime/PYTHONW.exe",
             "CCC-0.52.27-win64/app/runtime/pythonw.exe",
             "CCC-0.52.27-win64/app/runtime/example.db",
             "CCC-0.52.27-win64/app/RUNTIME/other",
             "../unrelated.exe",sym,junction)
        for name in bad:
            with self.subTest(name=name):
                self._package(extra=name)
                with self.assertRaises(install.InstallError):
                    self._prepare()
        self._state()
        self.assertEqual(list(self.base.glob(".ccc-update-*")),[])

    def test_disk_exhaustion_stops_before_activation(self):
        self._package()
        with patch.object(install.shutil,"disk_usage",return_value=Mock(free=1)),self.assertRaises(install.InstallError):
            self._prepare()
        self._state()

    def test_original_needs_real_parent_and_shutdown_marker(self):
        self._package()
        p=self._prepare()
        kernel=Mock()
        kernel.OpenProcess.return_value=77
        kernel.WaitForSingleObject.return_value=0
        with patch.object(install,"_kernel",return_value=(None,kernel)):
            with self.assertRaises(install.InstallError):
                install._parent_exited(p,os.getpid())
            kernel.CloseHandle.assert_called_once_with(77)
            install.authorize_exit(p)
            # In a real run 'armed' is created once by the helper with the handle open.
            (p/"armed").unlink()
            self.assertTrue(install._parent_exited(p,os.getpid()))

    def test_rollback_result_can_be_read_from_new_or_old_install(self):
        self._package()
        p=self._prepare()
        p,root,obj=install._plan(p)
        install._result(p,obj,"failed","保留原版")
        self.assertEqual(install.read_install_result(root),
                         {"state":"failed","version":"0.52.27","message":"保留原版"})
