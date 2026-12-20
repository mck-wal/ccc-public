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
    return {"draft": False, "prerelease": False, "tag_name": tag,
            "html_url": f"{upd.RELEASES}/tag/{tag}", "body": "修正开始时间",
            "assets": [{"name": name, "state": "uploaded", "size": 4800,
                        "browser_download_url": f"{upd.RELEASES}/download/{tag}/{name}"}]}


class UpdateTests(unittest.TestCase):
    def test_strict_numeric_comparison(self):
        for installed, state in [("0.52.9","newer"), ("0.52.24","current"), ("0.53.1","ahead")]:
            with self.subTest(installed=installed):
                r = upd.parse_release(record(), installed)
                self.assertEqual((r.version, r.state, r.notes), ("0.52.24",state,"修正开始时间"))

    def test_ignore_unpublished_nonstable_missing_package_and_unrelated_release(self):
        for key, value in [("draft",True),("prerelease",True),("tag_name","v0.52.24-rc1"),("assets",[]),
                           ("html_url","https://github.com/example/demo/releases/tag/v0.52.24")]:
            with self.subTest(key=key):
                with self.assertRaises(upd.UpdateUnavailable):
                    upd.parse_release(dict(record(), **{key:value}),"0.51.0")
        for key, value in [("name","Source code.zip"),("size",0),("state","open"),
                           ("browser_download_url","https://example.org/CCC.zip")]:
            d=record()
            d["assets"][0][key]=value
            with self.subTest(key=key):
                with self.assertRaises(upd.UpdateUnavailable):
                    upd.parse_release(d, "0.51.0")

    def test_public_get_only_to_fixed_destination_and_no_local_identifiers(self):
        resp=io.BytesIO(json.dumps(record()).encode())
        resp.geturl=lambda:upd.LATEST_API
        opener=Mock(return_value=resp)
        self.assertEqual(upd.check_release("0.50.0",opener=opener).state,"newer")
        opener.assert_called_once()
        req=opener.call_args.args[0]
        self.assertEqual((req.get_method(), req.full_url, req.data),("GET",upd.LATEST_API,None))
        self.assertEqual({name.lower() for name,_ in req.header_items()}, {"accept","user-agent"})

    def test_network_failure_invalid_or_oversized_payload(self):
        with self.assertRaises(upd.UpdateUnavailable):
            upd.check_release("0.50.0",opener=Mock(side_effect=TimeoutError()))
        for url,data in [(upd.LATEST_API,b"{}"),(upd.LATEST_API,b"bad json"),
                         (upd.LATEST_API, b"x"*(upd._LIMIT+1)),("https://example.org",b"{}")]:
            resp=io.BytesIO(data)
            resp.geturl=lambda:url
            with self.assertRaises(upd.UpdateUnavailable):
                upd.check_release("0.50.0",opener=Mock(return_value=resp))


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
