"""Manually drive quota opening through isolated Store and mock RPC."""
import sqlite3
from pathlib import Path
import tempfile
import unittest
from contextlib import closing
from types import SimpleNamespace

from ccc.engine import Engine
from ccc.store import Store
from tests.test_engine import Driver


class FakeOpening(Driver):
    def __init__(self):
        super().__init__()
        self.state="idle"
        self.clock=1800000000
        self.end=self.clock+18000
        self.sends=0
        self.terminal="completed"
        self.transport="ok"
        self.reads=0

    def call(self,method,*_):
        if method!="account/rateLimits/read":
            raise AssertionError("unexpected mock RPC: "+method)
        return {"accountId":"test-owner"}

    def read(self,rpc,pool):
        self.reads+=1
        rpc.call("account/rateLimits/read",{})
        return dict(account=self.acct,pool=pool,state=self.state,five_reset=self.end,
                    five_used={"active":3,"blocked":100}.get(self.state,0),week_used=8,
                    week_reset=self.clock+600000,retry_at=None)

    def trigger(self,rpc,before_send=None):
        if self.transport=="before":
            raise ConnectionError("before reservation")
        self.pulse_model,self.pulse_effort="gpt-test","low"
        before_send()
        self.sends+=1
        if self.transport=="after":
            raise TimeoutError("after mock acceptance")
        return {"thread_id":"opening-thread","turn_id":f"opening-{self.sends}"}

    def next_event(self,timeout):
        return {"method":"turn/completed","params":{"threadId":"opening-thread",
            "turn":{"id":f"opening-{self.sends}","status":self.terminal}}}

    def wait_token_usage(self,thread,turn,timeout):
        assert thread=="opening-thread" and turn==f"opening-{self.sends}"
        return {"total":41,"input":40,"output":1,"cached":0,"reasoning":None}


class OpeningHandoff(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path=Path(self.dir.name)/"opening.sqlite"
        self.db=Store(self.path)
        self.addCleanup(lambda:self.db.close())
        self.db.set(account="a",timer=True,queue=True,wrap_enabled=False)
        self.r=FakeOpening()
        self.restart()

    def restart(self,reopen=False):
        if reopen:
            self.db.close()
            self.db=Store(self.path)
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.r.clock)
        self.e.watch=SimpleNamespace()

    def tick(self):
        self.e.schedule(self.r)

    def advance(self,seconds):
        self.r.clock+=seconds
        self.r.end=self.r.clock+18000

    def reserve(self):
        at=self.r.clock
        return self.db.reserve_opening(at,{"account":"a","pool":"codex","at":at,"uncertain":True},
                                      expected_anchor={},state="pending",turn_status="sending")

    def test_idle_once_with_receipt_and_categorized_counters(self):
        self.tick(); self.tick()
        self.assertEqual(self.r.sends,1)
        row=self.db.openings()[0]
        self.assertEqual((row["turn_id"],row["turn_status"]),("opening-1","completed"))
        self.assertEqual([row[k] for k in ("total","input","output","cached","reasoning")],[41,40,1,0,None])
        self.assertNotEqual(row["state"],"confirmed")

    def test_accepted_failure_has_no_duplicate_even_if_time_passes(self):
        self.r.terminal="failed"
        self.tick()
        self.assertTrue(self.db.get("last_anchor")["uncertain"])
        self.assertEqual(self.db.openings()[0]["turn_status"],"failed")
        self.advance(36001); self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertEqual(len(self.db.openings()),1)

    def test_crash_after_reservation_remains_fenced_across_reopen(self):
        self.assertTrue(self.reserve())
        self.restart(reopen=True)
        self.advance(36001);self.tick()
        self.assertTrue(self.db.get("last_anchor")["uncertain"])
        self.assertEqual(self.db.openings()[0]["turn_status"],"uncertain")
        self.assertEqual(self.r.sends,0)

    def test_after_accept_transport_timeout_keeps_reservation(self):
        self.r.transport="after"; self.tick()
        self.restart(reopen=True); self.advance(18050)
        self.r.transport="ok";self.tick()
        self.assertEqual(self.r.sends,1)
        self.assertTrue(self.db.get("last_anchor")["uncertain"])

    def test_preflight_error_makes_no_reservation(self):
        self.r.transport="before";self.tick()
        self.assertFalse(self.db.get("last_anchor"))
        self.assertEqual(self.db.openings(),[])
        self.r.transport="ok";self.advance(121);self.tick()
        self.assertEqual(self.r.sends,1)

    def test_real_active_shape_then_observed_natural_boundary_allows_one_more(self):
        end=self.r.clock+18000; self.tick()
        self.advance(45); self.r.state="active"; self.r.end=end; self.tick()
        self.assertEqual(self.db.get("last_anchor")["confirmed_reset"],end)
        self.r.state="idle";self.advance(180); self.tick()
        self.assertEqual(self.r.sends,1)
        self.advance(end-self.r.clock+1);self.tick();self.tick()
        self.assertEqual(self.r.sends,2)

    def test_no_send_for_active_blocked_unknown_paused_disabled_or_wrong_account(self):
        for state in ("active","blocked","unknown"):
            self.r.state=state;self.tick()
        self.r.state="idle";self.db.set(paused=True);self.tick()
        self.db.set(paused=False,timer=False);self.tick()
        self.db.set(timer=True);self.r.acct="other"
        with self.assertRaises(PermissionError):self.tick()
        self.assertEqual(self.r.sends,0)
        self.assertEqual(self.db.openings(),[])

    def test_future_appointment_does_not_block_idle_opening(self):
        self.db.add("ordinary","fixture",self.dir.name,"gpt-test","high",due=self.r.clock+30)
        self.tick()
        self.assertEqual(self.r.sends,1)

    def test_first_two_reads_disagree_and_no_reservation_is_written(self):
        original=self.r.read
        def volatile(rpc,pool):
            if self.r.reads:
                self.r.state="active"
            return original(rpc,pool)
        self.r.read=volatile
        self.tick()
        self.assertEqual(self.r.sends,0)
        self.assertFalse(self.db.get("last_anchor"))

    def test_transaction_rolls_back_both_records(self):
        with self.db.db:
            self.db.db.execute("""create trigger reject_reserve before insert on cfg
               when new.k='last_anchor' begin select raise(abort,'test rollback'); end""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,"test rollback"): self.reserve()
        self.assertEqual(self.db.openings(),[])
        self.assertFalse(self.db.get("last_anchor"))

    def test_stale_second_writer_does_not_overwrite_first(self):
        self.assertTrue(self.reserve())
        with closing(Store(self.path)) as other:
            at=self.r.clock+1
            self.assertFalse(other.reserve_opening(at,{"account":"a","pool":"codex","at":at,"uncertain":True},
                expected_anchor={},state="pending",turn_status="sending"))
        self.assertEqual(len(self.db.openings()),1)
        self.assertEqual(self.db.get("last_anchor")["at"],self.r.clock)
