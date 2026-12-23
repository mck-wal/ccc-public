"""Private desktop integration checks for multi-workspace navigation and presentation."""
import os
from time import time
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import Mock

from ccc import ui
from ccc.engine import Engine
from ccc.store import Store
from ccc import quota
from ccc.workspaces import account_key
from tests.test_appointment_ui import walk, widget_with_text
from tests.test_usage_page_load import pump
from tests.test_workspaces import Login, PLUS, TEAM, PRO


@unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI")=="1","private desktop only")
class WorkspaceUiTests(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.addCleanup(self.store.close)
        self.rpc=Login()
        self.rpc.now=int(time())
        self.engine=Engine(self.store,self.rpc,quota,self.rpc)
        self.addCleanup(self.engine.release)
        self.engine.probe(self.rpc)
        self.store.opening(self.rpc.now-100,total=35,state="confirmed",model="gpt-test")
        self.rpc.visit(TEAM,"team",five=22,week=3)
        self.engine.probe(self.rpc)
        self.root=tk.Tk()
        self.addCleanup(self.close)
        self.errors=[]
        self.root.report_callback_exception=lambda *exc:self.errors.append(exc)
        self.tips=[]
        self.wake=Mock()
        ui.build(self.root,self.store,self.wake,lambda:False,Mock(),Mock(),self.tips.append)
        self.root.update()
        width,height=self.root.minsize()
        self.root.geometry(f"{width}x{height}")
        self.root.update()

    def close(self):
        for cb in self.root.tk.call("after","info"):
            self.root.tk.call("after","cancel",cb)
        self.root.destroy()

    def captions(self):
        return [str(w.cget("text")) for w in walk(self.root)
                if isinstance(w,(tk.Label,ttk.Label)) and w.winfo_viewable()]

    def test_dashboard_and_tray_follow_live_login_and_restrictions(self):
        self.assertIn("Business",self.tips[-1])
        self.assertIn("剩余 78%",self.captions())
        self.assertIn("剩余 97%",self.captions())
        self.assertNotIn(TEAM," ".join(self.captions()))
        self.rpc.visit(PRO,"pro",five=31,week=12)
        self.engine.probe(self.rpc)
        pump(self.root,lambda:"Pro" in self.tips[-1])
        self.assertIn("剩余 69%",self.captions())
        self.assertIn("剩余 88%",self.captions())
        self.assertTrue(any("当前 Pro" in text for text in self.captions()))
        self.rpc.visit(TEAM,"business",five=23,week=4,spendControlReached=True)
        self.engine.probe(self.rpc)
        pump(self.root,lambda:any("消费上限" in text for text in self.captions()))
        self.assertFalse(self.rpc.pulses or self.rpc.receipts or self.errors)

    def test_history_selection_is_read_only_on_both_pages(self):
        for title in ("自动开启用量","额度历史"):
            widget_with_text(self.root,title,(tk.Button,ttk.Button)).invoke()
            self.root.update()
            box=next(w for w in walk(self.root) if isinstance(w,ttk.Combobox) and w.winfo_viewable()
                     and any("Business" in v for v in w.cget("values")))
            self.assertIn("Business",box.get())
            box.set(next(v for v in box.cget("values") if "Plus" in v))
            box.event_generate("<<ComboboxSelected>>")
            self.root.update()
            self.assertTrue(any("历史读数" in text and "五小时剩 94%" in text for text in self.captions()))
            self.assertEqual(self.store.get("account"),account_key(TEAM))
            self.assertFalse(self.store.openings())
            self.assertFalse(self.rpc.pulses or self.rpc.receipts or self.errors)
            self.assertIn("Business",self.tips[-1])
        self.wake.assert_not_called()
