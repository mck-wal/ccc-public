import unittest
from ccc.overview import opening_wait_caption, summary
from ccc.store import Store

class QueueOverview(unittest.TestCase):
    def test_totals(self):
        jobs=[dict(state=s,kind=k,title="secret") for s,k in
              [("sending","new"),("wait","resume"),("wait","new"),("check","new"),
               ("pause","new"),("running","resume"),("done","new")]]
        line,tip=summary(jobs,{"state":"active","five_used":74.5,"week_used":17},True)
        for phrase in ("调度已暂停","正在执行 2","等待 2","续作 1","暂停 1","需核对 1"):
            self.assertIn(phrase,line)
        self.assertIn("25.5%",tip)
        self.assertIn("83%",tip)
        self.assertNotIn("secret",tip)
        self.assertLessEqual(len(tip),110)
    def test_unknown(self):
        _,tip=summary([],{"state":"unknown","five_used":0},False)
        self.assertNotIn("100%",tip)
        self.assertIn("待核实",tip)
    def test_aggregate_omits_prompt(self):
        s=Store(":memory:")
        self.addCleanup(s.close)
        s.set(account="a")
        from pathlib import Path
        job=s.add("private","private",str(Path.cwd()),"gpt-test","high")
        self.assertEqual(s.queue_status(),[dict(state="wait",kind="new")])
        s.action(job,"cancel")
        self.assertEqual(s.queue_status(),[])

class OpeningOverview(unittest.TestCase):
    def test_idle_never_claims_receipt_or_success_for_old_anchor(self):
        q={"state":"idle","account":"owner","pool":"codex"}
        anchor={"account":"owner","pool":"codex","at":95,"confirmed_reset":99}
        def label(**diag):
            return opening_wait_caption(q,anchor,enabled=True,paused=False,now=100,diagnostics=diag)
        self.assertIn("未开始计时",label(opening_phase="confirmed"))
        self.assertIn("12 秒后复查",label(opening_phase="retry",opening_retry_at=112))
        self.assertIn("未核实",label(quota_unavailable=True,opening_phase="confirmed"))

    def test_current_pending_does_not_turn_into_success(self):
        q={"state":"idle","account":"owner","pool":"codex"}
        anchor={"account":"owner","pool":"codex","at":95,"uncertain":True}
        def label(**diag):
            return opening_wait_caption(q,anchor,enabled=True,paused=False,now=100,diagnostics=diag)
        self.assertIn("暂不重复发送",label())
        self.assertEqual(label(opening_phase="accepted"),"已受理 · 等待额度确认")
        anchor["pool"]="different"
        self.assertIn("未开始计时",label(opening_phase="accepted"))
