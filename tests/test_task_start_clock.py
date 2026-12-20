"""Read-only ETA regression tests including the real isolated Tk screens."""
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path

from ccc.task_clock import start_label
from ccc.store import Store


class Clock(unittest.TestCase):
    tz = timezone(timedelta(hours=8))
    now = datetime(2026,12,21,4,22,tzinfo=tz).timestamp()
    reset = datetime(2026,12,21,7,2,18,tzinfo=tz).timestamp()

    def setUp(self):
        self.q = dict(pool="codex",account="a",state="blocked",retry_at=self.reset)
        self.cfg = dict(quota=self.q,pool="codex",account="a",last_probe=self.now,
                        queue=True,recovery=True)
        self.row = dict(state="wait",account="a",kind="resume")

    def fmt(self, **row):
        return start_label(self.row | row, self.cfg, now=self.now, tz=self.tz)

    def test_same_estimate_for_original_followup_and_natural_resume(self):
        await_quota=self.fmt(due=self.reset+1,quota_due=self.reset+1,quota_earliest=self.now-600)
        booked=self.fmt(due=self.now-2500,followup_due=self.now-2500)
        self.assertEqual(await_quota,booked)
        self.assertEqual(booked,"预计上午 07:02 开始 · 额度提前恢复则提前开始")

    def test_fixed_future_never_suggests_early_and_never_shows_creation_time(self):
        floor=self.now+3600
        s=self.fmt(due=floor,followup_due=floor)
        self.assertIn("07:02",s)
        self.assertIn("最早上午 05:22",s)
        self.assertNotIn("提前",s)
        s=self.fmt(due=self.reset+3600,kind="new")
        self.assertIn("08:02",s)
        self.assertNotIn("07:02",s)

    def test_do_not_invent_time_with_incomplete_quota_or_cross_account(self):
        self.q.update(five_reset=self.reset,week_reset=self.reset+8000,retry_at=None)
        self.assertEqual(self.fmt(),"等待额度恢复")
        self.q['retry_at']=self.now-5
        self.assertEqual(self.fmt(),"等待额度恢复")
        self.q['account']="other"
        self.assertNotIn("07:02",self.fmt())
        self.q['account']="a"
        self.cfg['last_probe']=self.now-86400
        self.assertNotIn("07:02",self.fmt())
        self.assertNotIn("07:02",self.fmt(account="b"))

    def test_actual_start_receipt_only_and_conditions(self):
        self.assertEqual(self.fmt(state="running",due=self.now-600,accepted_at=self.now),"已于上午 04:22 开始")
        self.assertEqual(self.fmt(state="done"),"")
        self.assertEqual(self.fmt(state="check"),"")
        self.cfg["paused"]=True
        self.assertIn("暂停",self.fmt())

    def test_recovery_and_two_windows_and_midnight(self):
        self.q["retry_at"]=self.reset+86400
        self.assertIn("12-22 上午 07:02",self.fmt())
        self.q["state"]="active"
        self.assertEqual(self.fmt(due=self.now-300,followup_due=self.now-300),"额度可用 · 等待调度")
        self.assertNotIn("提前",self.fmt(kind="new",due=self.reset))
        self.cfg["network"]=True
        self.assertIn("重试",self.fmt(network=1,due=self.now+300))


@unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI")=="1","run on the isolated Windows desktop")
class EntryPoint(unittest.TestCase):
    def test_overview_and_task_center_share_start_time_not_past_due(self):
        import tkinter as tk
        from tkinter import ttk
        from ccc import ui
        from tests.test_appointment_ui import walk,widget_with_text
        with tempfile.TemporaryDirectory() as td:
            s=Store(Path(td)/"sample.db")
            root=tk.Tk()
            try:
                now=int(time.time()); future=now+3900
                s.set(account="a",queue=True,recovery=True,last_probe=now,
                      quota=dict(account="a",pool="codex",state="blocked",retry_at=future))
                a=s.add("quota resume","",td,"gpt-x","high",thread_id="fixture-1",turn_id="r1",
                        due=future+1,account="a",quota_hint=("five",now-60))
                b=s.add("fixed original followup","lookup",td,"gpt-x","high",thread_id="fixture-2",turn_id="r2",
                        due=now-9000,account="a",_followup=True,permission_fingerprint="a"*64)
                self.assertTrue(a and b)
                expected=start_label(s.jobs(display=True)[0],dict(quota=s.get("quota"),account="a",pool="codex",
                                     recovery=True,queue=True,last_probe=now),now=now)
                self.assertIn("提前",expected)
                ui.build(root,s,lambda *_:None,lambda:False,lambda _on:None,lambda:None)
                root.update()
                self.assertEqual(sum(isinstance(w,tk.Label) and w.winfo_ismapped() and w["text"]==expected for w in walk(root)),2)
                widget_with_text(root,"任务中心",(tk.Button,)).invoke();root.update()
                tree=next(w for w in walk(root) if isinstance(w,ttk.Treeview) and w.exists(str(a)) and w.winfo_ismapped())
                self.assertEqual(tree.set(str(a),"note"),expected)
                self.assertEqual(tree.set(str(b),"note"),expected)
                with s.lock,s.db:
                    s.db.execute("update jobs set state='sending' where id=?",(a,))
                    s.db.execute("update jobs set state='running',submission='accepted' where id=?",(a,))
                self.assertGreaterEqual(s.jobs(display=True)[0]["accepted_at"],now)
                self.assertNotIn("accepted_at",s.jobs()[0])
            finally:
                for timer in root.tk.call("after","info"):
                    root.tk.call("after","cancel",timer)
                root.destroy();s.close()
