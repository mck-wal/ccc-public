"""Interaction regressions for the actual 用量统计 tab refresh entry point."""
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from ccc.cards_ui import build


def pump(root, condition, timeout=4):
    until = time.monotonic()+timeout
    while not condition() and time.monotonic()<until:
        root.update()
        time.sleep(.005)
    if not condition():
        raise AssertionError("Timed out waiting for a dashboard state")


class UsagePageLoadTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.root.geometry("820x560")
        self.store=Mock()
        self.store.parents.return_value={}
        self.store.history.return_value=[]
        self.store.get.return_value=None
        self.store.usage_rows.return_value=[]
        self.refresh=build(self.root,self.store)
        self.p=self.refresh.__self__
        self.p.account_loader=Mock()
        self.p.account_loader.snapshot.return_value=({}, [], False, 1)

    def test_slow_initial_read_allows_ui_to_paint_and_only_then_shows_real_empty(self):
        gate, began=threading.Event(),threading.Event()
        self.addCleanup(gate.set)
        ui_thread=threading.get_ident()
        worker=[]
        def read(**kwargs):
            worker.append(threading.get_ident())
            began.set()
            gate.wait(4)
            return []
        self.store.usage_rows.side_effect=read
        self.refresh()
        pump(self.root,began.is_set)
        self.root.update()
        self.assertTrue(self.p.load_cover.winfo_viewable())
        self.assertIn("正在加载",self.p.load_title.cget("text"))
        self.assertNotEqual(worker,[ui_thread])
        tick=[]
        self.root.after(10,lambda:tick.append(True))
        pump(self.root,lambda:bool(tick))
        self.assertEqual(self.p.load_state,"initial")
        gate.set()
        pump(self.root,lambda:self.p.load_state=="ready")
        self.assertFalse(self.p.load_cover.winfo_ismapped())
        self.assertIn("0 个会话",self.p.list_meta_var.get())

    def test_missing_initial_account_snapshot_finishes_without_another_revision(self):
        done=threading.Event()
        self.p.account_loader.snapshot.side_effect=lambda:({},[],not done.is_set(),1)
        self.refresh()
        pump(self.root,lambda:self.p.account_loader.snapshot.called)
        self.assertEqual(self.p.load_state,"initial")
        done.set()
        pump(self.root,lambda:self.p.load_state=="ready")
        self.assertEqual(self.store.usage_rows.call_count,1)

    def test_read_failure_offers_retry_refresh_failure_preserves_previous_data(self):
        self.store.usage_rows.side_effect=OSError("fixture")
        self.refresh()
        pump(self.root,lambda:self.p.load_state=="failed")
        self.assertEqual(self.p.load_retry.winfo_manager(),"pack")
        self.assertNotIn("暂无",self.p.load_detail.cget("text"))
        self.store.usage_rows.side_effect=None
        self.store.usage_rows.return_value=[
            dict(ts=int(time.time()),thread_id="session",turn="one",model="fixture",
                 input=45,cached=12,output=5,reasoning=0,total=50)]
        self.p.load_retry.invoke()
        pump(self.root,lambda:self.p.load_state=="ready")
        rows=list(self.p.all_rows)
        self.assertEqual(rows[0]["total"],50)
        self.store.usage_rows.side_effect=OSError("fixture")
        self.refresh()
        pump(self.root,lambda:self.p.load_state=="stale")
        self.assertEqual(self.p.all_rows,rows)
        self.assertEqual(self.p.badge_retry.winfo_manager(),"pack")
        self.assertFalse(self.p.load_cover.winfo_ismapped())

    def test_slow_attribution_shows_known_machine_data_without_enabling_scoped_export(self):
        done=threading.Event()
        self.p.account_loader.snapshot.side_effect=lambda:({},[],not done.is_set(),1)
        self.store.usage_rows.return_value=[
            dict(ts=int(time.time()),thread_id="demo",turn="one",model="demo",
                 input=40,cached=2,output=2,reasoning=0,total=42)]
        with patch("ccc.usage_page_state.ACCOUNT_PREVIEW_AFTER",0.01):
            self.refresh()
            pump(self.root,lambda:self.p.load_state=="partial")
            self.assertTrue(self.p._snapshot_running)
            self.assertEqual(self.p.all_rows[0]["total"],42)
            self.assertEqual(str(self.p.account_box.cget("state")),"disabled")
            self.assertEqual(str(self.p.current_csv_button.cget("state")),"disabled")
            done.set()
            pump(self.root,lambda:self.p.load_state=="ready")
            self.assertEqual(str(self.p.account_box.cget("state")),"readonly")
            self.assertEqual(str(self.p.current_csv_button.cget("state")),"normal")

    def test_render_error_does_not_leave_interminable_loading_and_can_retry(self):
        with patch.object(self.p,"render",side_effect=ValueError("synthetic bad row")):
            self.refresh()
            pump(self.root,lambda:self.p.load_state=="failed")
        self.p.load_retry.invoke()
        pump(self.root,lambda:self.p.load_state=="ready")
        self.assertFalse(self.p._snapshot_running)

    def test_refresh_coalesces_and_disposal_never_applies_late_worker(self):
        gate,began=threading.Event(),threading.Event()
        self.addCleanup(gate.set)
        def read(**kwargs):
            began.set()
            gate.wait(3)
            return []
        self.store.usage_rows.side_effect=read
        self.refresh()
        pump(self.root,began.is_set)
        self.refresh()
        self.refresh()
        self.assertEqual(self.store.usage_rows.call_count,1)
        self.p.page.destroy()
        gate.set()
        self.root.update()
        self.assertTrue(self.p._snapshot_stop.is_set())
        self.p.account_loader.close.assert_called_once()
        self.assertFalse(self.p._snapshot_ready)


    def test_dispose_removes_own_tk_callbacks_without_erasing_other_bindings(self):
        own_traces = list(self.p._variable_traces)
        self.assertTrue(own_traces)
        other = self.root.bind("<MouseWheel>", lambda event: None, add="+")
        own_wheel = dict(self.p._wheel_bindings)["<MouseWheel>"]
        self.assertIn(own_wheel, self.root.bind("<MouseWheel>"))
        self.p.search_var.set("demo")
        self.assertIsNotNone(self.p.search_after)
        self.p.page.destroy()
        self.assertIsNone(self.p.search_after)
        self.assertNotIn(own_wheel, self.root.bind("<MouseWheel>"))
        self.assertIn(other, self.root.bind("<MouseWheel>"))
        for variable, command in own_traces:
            self.assertNotIn(command, str(variable.trace_info()))
