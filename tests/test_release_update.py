import io
from contextlib import closing
import json
import tempfile
import time
import tkinter as tk
from tkinter import ttk
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from ccc import __version__, release_update as upd, ui
from ccc.store import Store
from tests.test_appointment_ui import widget_with_text, walk


def record(version="0.52.24"):
    tag = "v" + version
    name = f"CCC-{version}-Windows-x64.zip"
    return {"schema": 1, "channel": "stable", "platform": "windows-x64",
            "tag": tag, "notes": "修正开始时间", "asset_name": name,
            "asset_size": 4800, "sha256": "ab" * 32}


class UpdateTests(unittest.TestCase):
    def test_strict_numeric_comparison(self):
        for installed, state in [("0.52.9","newer"), ("0.52.24","current"), ("0.53.1","ahead")]:
            with self.subTest(installed=installed):
                r = upd.parse_manifest(record(), installed)
                self.assertEqual((r.version, r.state, r.notes), ("0.52.24",state,"修正开始时间"))

    def test_ignore_nonstable_or_unsafe_manifest(self):
        for key, value in [("schema", True), ("schema", 2), ("platform", "linux-x64"),
                           ("channel", "beta"), ("tag", "0.52.24"), ("tag", "v0.52.24-rc1"),
                           ("tag", "v0.52.24/../../../tag/stable"), ("tag", "v0.052.24"),
                           ("asset_name", "../CCC-0.52.24-Windows-x64.zip"),
                           ("asset_name", "CCC-0.52.24-Windows-arm64.zip"), ("asset_size", 0),
                           ("asset_size", True), ("asset_size", 5.5), ("sha256", "AB" * 32),
                           ("sha256", "sha256:" + "ab" * 32), ("sha256", "ab" * 31), ("notes", None)]:
            with self.subTest(key=key):
                with self.assertRaises(upd.UpdateUnavailable):
                    upd.parse_manifest(dict(record(), **{key: value}), "0.51.0")

    def test_one_public_get_to_fixed_static_destination_and_no_identifiers(self):
        data = dict(record(), asset_url="https://example.org/install.exe", html_url="http://example.org")
        resp=io.BytesIO(json.dumps(data).encode())
        resp.geturl=lambda:upd.MANIFEST_URL
        opener=Mock(return_value=resp)
        r = upd.check_release("0.50.0", opener=opener)
        self.assertEqual((r.state, r.tag, r.asset_name, r.asset_size, r.sha256),
                         ("newer", "v0.52.24", data["asset_name"], 4800, "ab" * 32))
        opener.assert_called_once()
        req=opener.call_args.args[0]
        self.assertEqual((req.get_method(), req.full_url, req.data),
                         ("GET", "https://raw.githubusercontent.com/mck-wal/ccc-public/main/update/stable-win-x64.json", None))
        self.assertEqual({name.lower(): value for name, value in req.header_items()},
                         {"accept": "application/json", "user-agent": "CCC-Update-Check",
                          "cache-control": "no-cache"})

    def test_release_notes_are_bounded_plain_printable_text(self):
        text = "\n".join(["a\0\ud800\u202eb", "x" * 450, "3", "4", "5", "6"])
        r = upd.parse_manifest(dict(record(), notes=text), "0.52.24")
        self.assertEqual(len(r.notes), 440)
        self.assertTrue(r.notes.startswith("ab\n"))
        self.assertTrue(r.notes.endswith("…"))


class UpdateEntryTests(unittest.TestCase):
    def test_settings_entry_is_opt_in_checks_and_opens_only_official_page(self):
        with tempfile.TemporaryDirectory() as folder, closing(Store(Path(folder)/"sample.sqlite")) as db:
            try:
                root=tk.Tk()
            except tk.TclError as exc:
                self.skipTest("No graphics display: "+str(exc))
            try:
                with patch.object(upd,"check_release",return_value=upd.Release("88.0.1","newer","发行摘要")) as check, \
                     patch("ccc.release_update_ui.webbrowser.open",return_value=True) as browser:
                    ui.build(root, db, lambda *_:None, lambda:False, lambda _:None, lambda:None)
                    root.update()
                    next(w for w in walk(root) if getattr(w,"ccc_view_title",None)=="设置").invoke()
                    root.update()
                    book=next(w for w in walk(root) if isinstance(w,ttk.Notebook) and w.winfo_viewable()
                              and "关于与更新" in [w.tab(t,"text") for t in w.tabs()])
                    tab=next(t for t in book.tabs() if book.tab(t,"text")=="关于与更新")
                    book.select(tab)
                    root.update()
                    page=book.nametowidget(tab)
                    check.assert_not_called()
                    browser.assert_not_called()
                    btn=widget_with_text(page,"检查更新")
                    self.assertTrue(btn.winfo_ismapped())
                    btn.invoke()
                    self.assertTrue(btn.instate(["disabled"]))
                    until=time.monotonic()+3
                    while btn.instate(["disabled"]) and time.monotonic()<until:
                        root.update()
                        time.sleep(.01)
                    self.assertFalse(btn.instate(["disabled"]))
                    check.assert_called_once_with(__version__)
                    self.assertTrue(widget_with_text(page,"有新版本  88.0.1").winfo_ismapped())
                    self.assertTrue(widget_with_text(page,"发行说明\n发行摘要").winfo_ismapped())
                    browser.assert_not_called()
                    widget_with_text(page,"打开官方发行页").invoke()
                    browser.assert_called_once_with(upd.RELEASES)
            finally:
                for cb in root.tk.call("after","info"):
                    root.after_cancel(cb)
                root.destroy()
