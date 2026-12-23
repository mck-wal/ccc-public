"""End-to-end scheduler gates against real business work (fixture RPCs + SQLite only)."""
import unittest
from unittest.mock import patch
from ccc.engine import WORK_QUOTA_READBACK_GRACE as GRACE
from ccc.overview import opening_wait_caption
from ccc.rpc import ActiveWriterError
from tests import test_opening_handoff as fixture


class BusinessReadback(unittest.TestCase):
    setUp=fixture.OpeningHandoff.setUp
    restart=fixture.OpeningHandoff.restart
    tick=fixture.OpeningHandoff.tick
    advance=fixture.OpeningHandoff.advance

    def add_resume(self):
        self.db.set(recovery=True)
        return self.db.add("原会话","继续",self.dir.name,"gpt-test","low",thread_id="video",turn_id="old")

    def native(self):
        self.add_resume()
        def busy(*_): raise ActiveWriterError("fixture: existing owner")
        def enqueue(rpc,*_):
            self.nonce=rpc.before_turn()
            return "queue-1"
        self.r.resume=busy
        self.r.supports_owner_queue=lambda:True
        self.r.enqueue_resume=enqueue
        self.tick()
        self.assertEqual((self.db.jobs()[0]["state"],self.db.jobs()[0]["submission"]),("check","unknown"))
        self.assertEqual(self.db.pending(self.r.clock)["native_queue_id"],"queue-1")
        self.assertEqual(self.r.sends,0)

    def test_native_queue_admitted_before_delayed_positive_read_and_survives_restart(self):
        # Old bug: native enqueue 18:33:28, real turn 18:33:36, opener 18:33:51;
        # quota first became positive at 18:34:00 (32s after enqueue).
        self.native()
        self.advance(23)
        self.restart(reopen=True)
        self.tick()
        self.assertEqual(self.e._opening_phase,"work_wait")
        self.assertIn("未另发",opening_wait_caption(self.e.snap,{},enabled=True,paused=False,
            now=self.r.clock,diagnostics={"opening_phase":"work_wait"}))
        self.advance(9)
        self.r.state="active"
        self.tick()
        self.assertEqual((self.r.sends,self.db.openings(),self.db.get("last_anchor")),(0,[],{}))
        self.assertNotEqual(self.e._opening_phase,"confirmed")

    def test_upgrade_with_only_legacy_queue_receipt_uses_its_original_timestamp(self):
        # v0.52.36 already persisted native queue acceptance and workspace in
        # restores, but did not have the per-workspace write-attempt fence.
        with patch("ccc.store.time.time",return_value=self.r.clock):
            self.native()
        with self.db.db:
            self.db.db.execute("delete from cfg where k like 'opening_work_v1:%'")
        self.advance(23);self.restart(reopen=True);self.tick()
        self.assertEqual(self.r.sends,0)
        self.advance(GRACE);self.tick();self.tick()
        self.assertEqual(self.r.sends,1)

    def test_pending_without_actual_usage_eventually_allows_one_opener(self):
        self.native()
        mark=self.db.opening_work_at("a","codex")
        self.advance(GRACE-1);self.tick()
        self.assertEqual(self.r.sends,0)
        self.advance(2);self.tick();self.tick()
        self.assertEqual(self.db.opening_work_at("a","codex"),mark)
        self.assertEqual(self.r.sends,1)
        self.assertEqual(self.db.jobs()[0]["state"],"check")

    def test_direct_resume_and_due_appointment_parallel_go_first(self):
        self.add_resume()
        self.db.add("新预约","正事",self.dir.name,"gpt-test","low")
        self.tick()
        self.assertEqual(len(self.r.sent),2)
        self.assertEqual({j["state"] for j in self.db.jobs()},{"running"})
        self.advance(42);self.tick()
        self.assertEqual((self.r.sends,self.db.openings()),(0,[]))

    def test_failed_before_any_submission_leaves_no_grace_and_no_deadlock(self):
        self.add_resume()
        def refuse(*_): raise ActiveWriterError("already busy, definitely not submitted")
        self.r.resume=refuse
        self.tick()
        self.assertEqual(self.db.jobs()[0]["submission"],"not_sent")
        self.assertIsNone(self.db.opening_work_at("a","codex"))
        self.assertEqual(self.r.sends,1)

    def test_proven_external_successor_yields_without_claiming_ccc_opened(self):
        self.add_resume()
        self.r.inspect_thread=lambda *_: dict(thread_id="video",turn_id="manual",status="running")
        with patch("ccc.engine.owner_queue.confirmed_successor",return_value=True):
            self.tick()
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
        self.assertEqual(self.db.jobs()[0]["submission"],"not_sent")
        self.advance(40);self.tick()
        self.assertEqual((self.r.sends,self.db.openings()),(0,[]))

    def test_other_workspace_and_other_pool_do_not_inherit_grace(self):
        self.native();self.advance(20)
        self.db.set(account="b");self.r.acct="b"
        self.e._workspace_changed()
        self.tick()
        self.assertIsNone(self.db.opening_work_at("b","codex"))
        self.assertEqual((self.r.sends,self.db.openings()[0]["account"]),(1,"b"))
        self.db.set(account="a",pool="another")
        self.assertIsNone(self.db.opening_work_at("a","another"))

    def test_idle_proof_started_during_grace_cannot_authorize_opener(self):
        self.native();self.advance(GRACE+1)
        q=self.r.read(self.r,"codex")
        oldproof=dict(q,idle_observed_from=self.r.clock-21,idle_observed_to=self.r.clock)
        self.assertIsNone(self.e._opening_submit(self.r,q,reader=lambda _:oldproof))
        self.assertEqual((self.e._opening_phase,self.r.sends),("work_wait",0))
        self.advance(22);self.tick()
        self.assertEqual(self.r.sends,1)

    def test_scheduler_positive_or_weekly_block_during_dedicated_final_read_wins(self):
        q=self.e.probe(self.r)
        for state in ("active","blocked"):
            def late_reader(_):
                self.advance(1)
                self.db.set(quota=dict(q,state=state),last_probe=self.r.clock)
                return q  # stale dedicated idle
            self.e._opening_submit(self.r,q,reader=late_reader)
            self.assertEqual((self.r.sends,self.db.openings()),(0,[]))

    def test_if_opener_already_admitted_jobs_do_not_wait_for_it(self):
        self.r.next_event=lambda *_: None
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.add_resume()
        self.tick() # same instant; the dedicated opening turn is still in flight
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(self.db.jobs()[0]["state"],"running")
