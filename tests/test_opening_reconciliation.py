"""Window opening: never confuse an unsubmitted retry with a quota receipt."""
from unittest import TestCase
from unittest.mock import patch

from ccc import quota
from tests import test_opening_handoff as handoff
from tests.test_quota import FakeRpc, NOW, usage_reply


class OpeningReconciliation(TestCase):
    setUp = handoff.OpeningHandoff.setUp
    restart = handoff.OpeningHandoff.restart
    tick = handoff.OpeningHandoff.tick
    advance = handoff.OpeningHandoff.advance

    def reads(self, states):
        original = self.r.read
        self.states = iter(states)
        def read(rpc, pool):
            self.r.state = next(self.states)
            return original(rpc, pool)
        self.r.read = read

    def test_transient_unknown_reuses_preflight_and_sends_just_once(self):
        self.reads(["idle","unknown","idle","idle","active"])
        self.tick()
        self.assertEqual((self.r.sends,self.r.reads),(1,3))
        self.assertEqual(self.db.diagnostics["opening_phase"],"accepted")
        self.assertNotEqual(self.db.openings()[0]["state"],"confirmed")
        self.advance(25)
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.tick()
        self.assertEqual(self.db.openings()[0]["state"],"confirmed")

    def test_repeated_mixed_reads_are_not_successes_and_reschedule_after_one_extra_read(self):
        self.reads(["idle","unknown","unknown","idle","idle"])
        self.tick()
        self.assertEqual((self.r.sends,self.r.reads),(0,3))
        self.assertFalse(self.db.openings())
        self.assertEqual(self.db.diagnostics["opening_phase"],"retry")
        self.assertIn("没有提交",self.db.diagnostics["opening_detail"])
        due=self.db.diagnostics["opening_retry_at"]
        self.assertGreater(due,self.r.clock)
        self.assertLessEqual(due,self.r.clock+10)
        self.e.next_read=self.r.clock+60  # simulate overlapping monitor refresh
        self.advance(due-self.r.clock)
        self.e.step()
        self.assertEqual(self.r.sends,1)
        self.assertIsNone(self.db.diagnostics["opening_retry_at"])

    def test_already_open_or_blocked_on_third_sample_never_sends(self):
        for terminal in ("active","blocked"):
            with self.subTest(terminal=terminal):
                self.r.read=type(self.r).read.__get__(self.r)
                self.reads(["idle","unknown",terminal])
                self.advance(45)
                self.tick()
                self.assertFalse(self.db.get("last_anchor"))
                self.assertEqual(self.r.sends,0)
                self.assertNotEqual(self.db.diagnostics["opening_phase"],"confirmed")
                self.assertIsNone(self.db.diagnostics["opening_retry_at"])

    def test_late_turn_reply_does_not_downgrade_already_confirmed_quota(self):
        trigger=self.r.trigger
        def interleaved(rpc,before_send):
            ref=trigger(rpc,before_send)
            self.advance(5)
            self.r.state="active"
            self.e.probe(self.r)
            return ref
        self.r.trigger=interleaved
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertEqual(self.db.openings()[0]["state"],"confirmed")
        self.assertEqual(self.db.diagnostics["opening_phase"],"confirmed")
        self.assertIsNone(self.e.anchor)

    def test_paid_turn_receipt_lost_does_not_enter_pre_send_retry(self):
        self.r.transport="after"
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertEqual(self.db.diagnostics["opening_phase"],"pending")
        self.assertIsNone(self.db.diagnostics["opening_retry_at"])
        self.r.transport="ok"
        self.advance(200)
        self.tick()
        self.assertEqual(self.r.sends,1)

    def test_overlapping_main_read_cannot_certify_new_anchor(self):
        at=self.r.clock
        original=self.r.read
        def race(rpc,pool):
            # Read was already in flight when the dedicated lane reserved at
            # the exact same wall-clock second. A stale active read returns.
            before=self.r.clock
            self.assertTrue(self.db.reserve_opening(before,{
                "account":"a","pool":"codex","at":before,"uncertain":True},
                expected_anchor={},state="pending",turn_status="sending"))
            self.r.state="active"
            return original(rpc,pool)
        self.r.read=race
        self.e.probe(self.r)
        self.assertEqual(self.db.get("last_anchor")["at"],at)
        self.assertNotIn("confirmed_reset",self.db.get("last_anchor"))
        self.r.read=original
        self.r.state="idle"; self.advance(30)
        self.e.probe(self.r)
        self.assertNotIn("confirmed_reset",self.db.get("last_anchor"))
        self.r.state="active"; self.advance(30)
        self.e.probe(self.r)
        self.assertEqual(self.db.diagnostics["opening_phase"],"confirmed")


    def test_unverified_old_receipt_recovers_only_in_a_new_proven_idle_cycle(self):
        self.r.transport="after"; self.tick()
        old=self.db.openings()[0]
        self.restart(reopen=True)
        self.r.transport="ok"
        original=self.r.read
        def proved(rpc,pool):
            return dict(original(rpc,pool),idle_observed_from=self.r.clock-22,
                        idle_observed_to=self.r.clock,five_reset=self.r.clock+18000)
        self.r.read=proved
        self.advance(18000+120+22)
        self.tick()
        self.assertEqual(self.r.sends,1)  # fresh pair must *start* after the guard
        self.advance(1)
        self.tick(); self.tick()
        self.assertEqual(self.r.sends,2)
        self.assertEqual(len(self.db.openings()),2)
        self.assertEqual(self.db.openings()[1]["ts"],old["ts"])
        self.assertEqual(self.db.openings()[1]["state"],"unknown")
        self.assertNotEqual(self.db.openings()[0]["state"],"confirmed")

    def test_old_receipt_rechecks_fresh_proof_immediately_before_new_turn(self):
        self.r.transport="after"; self.tick()
        self.advance(20000)
        self.r.transport="ok"
        original=self.r.read
        pair=(self.r.clock-22,self.r.clock)
        reads=iter((pair, (self.r.clock-200,self.r.clock-178)))
        def read(rpc,pool):
            start,end=next(reads)
            return dict(original(rpc,pool),idle_observed_from=start,idle_observed_to=end)
        self.r.read=read
        self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertEqual(self.db.diagnostics["opening_phase"],"pending")

    def test_ambiguous_old_anchor_needs_full_same_pool_new_idle_evidence(self):
        from ccc.engine import opening_can_reserve
        at=self.r.clock
        now=at+36000
        seen={"account":"a","pool":"codex","at":at}
        q=dict(account="a",pool="codex",state="idle",five_used=0,week_used=5,
               five_reset=now+18000,idle_observed_from=now-22,idle_observed_to=now)
        self.assertTrue(opening_can_reserve(seen,q,now))
        for overrides in ({"pool":"other"},{"five_used":None},{"week_used":100},
                {"idle_observed_from":now-3},{"idle_observed_to":now+1},
                {"idle_observed_from":now-300,"idle_observed_to":now-278},
                {"five_reset":at+18000},{"state":"unknown"},{"state":"blocked"}):
            with self.subTest(overrides=overrides):
                self.assertFalse(opening_can_reserve(seen,dict(q,**overrides),now))


class FreshZeroBoundary(TestCase):
    def test_stale_or_implausible_fixed_boundary_is_not_an_open_window(self):
        for offset,elapsed,week in ((-3,22,NOW+90000),(5000,1,NOW+90000),
                                    (18000,22,None),(29000,22,NOW+90000)):
            with self.subTest(offset=offset,elapsed=elapsed,week=week):
                rpc=FakeRpc(usage_replies=[
                    usage_reply(five_reset=NOW+offset),
                    usage_reply(five_reset=NOW+offset,week_reset=week)])
                with patch("ccc.quota.time.time",side_effect=[NOW,NOW+elapsed]),patch("ccc.quota.time.sleep"):
                    self.assertEqual(quota.read(rpc)["state"],"unknown")
