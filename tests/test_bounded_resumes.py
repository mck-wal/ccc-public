"""Quota-return admission tested through the engine, never a real Codex account."""
from threading import Event, Thread
from hashlib import sha256
import unittest

from ccc.engine import Engine, MAX_RESUMES_IN_FLIGHT
from ccc.rpc import ActiveWriterError
from tests import test_engine as base
from tests.test_lane_live_paths import Local
from tests.test_quota import usage_reply


class BoundedResumes(unittest.TestCase):
    setUp, add = base.Tests.setUp, base.Tests.add

    def tearDown(self):
        self.e.stop.set()
        self.e.wake()
        base.Tests.tearDown(self)

    def driver(self):
        self.per_thread = {}
        self.turns = {}
        self.closed = []
        self.steers = []
        self.quota = usage_reply(account_id="owner", five=2, week=10)
        outer = self

        class Client(Local):
            def __init__(self,isolated=False):
                super().__init__(isolated=isolated)
                self.reads=0
            def call(self,method,*args,**kw):
                if method=="account/rateLimits/read":
                    self.reads+=1
                    return outer.quota
                if method=="turn/steer":
                    target=args[0]
                    outer.steers.append((target["threadId"],self))
                    return {"turnId":target["expectedTurnId"]}
                return super().call(method,*args,**kw)
            def __exit__(self,*args):
                outer.closed.append(self)
            def supports_owner_queue(self):
                return False

        def inspect(rpc,tid):
            return dict(thread_id=tid, turn_id="turn-"+tid if tid in self.turns else "old",
                        status=self.turns.get(tid,"quota"))
        def send(rpc,tid,old,prompt,*args):
            rpc.before_turn()
            self.per_thread[tid]=rpc
            self.turns[tid]="running"
            self.r.sent.append(tid)
            return dict(thread_id=tid,turn_id="turn-"+tid)
        self.r.Rpc=Client
        self.r.inspect_thread=inspect
        self.r.resume=send
        self.e.owner="owner"
        account=sha256(b"owner").hexdigest()[:16]
        self.r.acct=account
        self.e._async_receipts=False
        self.db.set(timer=False,account=account)
        return Client

    def test_async_actual_loop_admits_next_before_prior_turn_ends_without_sharing_clients(self):
        self.driver()
        n=MAX_RESUMES_IN_FLIGHT
        for i in range(n+1):
            self.add(str(i))
        entered, allow, full, last=Event(),Event(),Event(),Event()
        original=self.r.resume
        def send(rpc,tid,*args):
            if tid=="0":
                entered.set()
                if not allow.wait(4):
                    raise AssertionError("fixture did not release first submit")
            result=original(rpc,tid,*args)
            if len(self.r.sent)==n: full.set()
            if len(self.r.sent)==n+1: last.set()
            return result
        self.r.resume=send
        runner=Thread(target=self.e.run)
        runner.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertFalse(full.is_set())
            self.assertEqual(self.r.sent,[])
            allow.set()
            self.assertTrue(full.wait(3),"later originals waited for the first turn to finish")
            self.assertEqual(self.r.sent,list(map(str,range(n))))
            self.assertFalse(last.is_set())
            self.assertEqual(len({id(rpc) for rpc in self.per_thread.values()}),n)
            self.assertTrue(all(rpc.reads>=2 for rpc in self.per_thread.values()))
            self.turns["0"]="completed"
            self.clock+=50
            self.e.wake()
            self.assertTrue(last.wait(5),"free slot not reused while other turns still generate")
            self.assertEqual(self.r.sent,list(map(str,range(n+1))))
        finally:
            allow.set()
            self.e.stop.set()
            self.e.wake()
            runner.join(6)
            self.assertFalse(runner.is_alive())

    def test_sync_capacity_restart_monitor_all_and_steer_through_actual_connections(self):
        Client=self.driver()
        n=MAX_RESUMES_IN_FLIGHT
        ids=[self.add(str(i)) for i in range(n+1)]
        for _ in range(n+2): self.e.schedule(Client())
        self.assertEqual(self.r.sent,list(map(str,range(n))))
        for j in self.db.jobs():
            if j["state"]=="running":
                self.assertIs(self.e.client_for_job(j),self.per_thread[j["thread_id"]])
        self.e.release()
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.clock)
        self.e.watch=base.SimpleNamespace(scan=lambda *a:None)
        self.e.step()
        self.assertEqual(len(self.r.sent),n,"restart must not duplicate running originals")
        self.turns["1"]="completed"
        self.clock+=50
        self.e.step()
        states={j["id"]:j["state"] for j in self.db.jobs()}
        self.assertEqual(states[ids[1]],"done")
        self.assertEqual(states[ids[-1]],"running")
        self.assertEqual(len(self.r.sent),n+1)
        self.e.step()
        self.assertNotIn("resume:"+str(ids[1]),self.e._lanes)

    def test_weekly_quota_empty_after_first_receipt_prevents_second_even_if_outer_sample_active(self):
        Client=self.driver()
        self.add("first"); self.add("second")
        self.e.schedule(Client())
        self.quota=usage_reply(account_id="owner",five=3,week=100)
        self.e.schedule(Client())
        self.assertEqual(self.r.sent,["first"])
        self.assertEqual({j["thread_id"]:j["state"] for j in self.db.jobs()},
                         {"first":"running","second":"wait"})

    def test_unknown_receipt_protects_own_thread_and_counts_towards_cap(self):
        Client=self.driver()
        a=self.add("ambiguous")
        self.db.change(a,"wait",state="sending")
        self.db.prepare_receipt(a,"ambiguous","old","resume")
        self.db.change(a,"sending",state="check")
        self.db.add("same","different",self.tmp.name,"gpt-6.2-sol","high",
                    thread_id="ambiguous",turn_id="older")
        for i in range(MAX_RESUMES_IN_FLIGHT+1): self.add(str(i))
        for _ in range(8): self.e.schedule(Client())
        self.assertIsNotNone(self.db.receipt_status(a))
        self.assertEqual(self.r.sent,list(map(str,range(MAX_RESUMES_IN_FLIGHT-1))))

    def test_writer_failure_without_any_receipt_does_not_take_up_capacity(self):
        Client=self.driver()
        self.add("writer")
        for i in range(MAX_RESUMES_IN_FLIGHT): self.add(str(i))
        original=self.r.resume
        def busy(rpc,tid,*args):
            if tid=="writer": raise ActiveWriterError("fixture non-supporting native writer")
            return original(rpc,tid,*args)
        self.r.resume=busy
        for _ in range(MAX_RESUMES_IN_FLIGHT+2): self.e.schedule(Client())
        row=next(j for j in self.db.jobs() if j["thread_id"]=="writer")
        self.assertEqual((row["state"],row["submission"],row["writer_retries"]),("wait","not_sent",1))
        self.assertEqual(len(self.r.sent),MAX_RESUMES_IN_FLIGHT)

    def test_lost_ack_keeps_original_host_alive_until_receipt_and_finish(self):
        Client=self.driver()
        target=self.add("lost"); self.add("other")
        orig=self.r.resume
        def lose(rpc,tid,*args):
            result=orig(rpc,tid,*args)
            if tid=="lost":
                raise TimeoutError("fixture: accepted on host but reply was lost")
            return result
        self.r.resume=lose
        self.e.schedule(Client())
        record=self.db.pending(self.clock)
        self.assertEqual(record["job"],target)
        owner=self.per_thread["lost"]
        self.e.step()
        self.assertNotIn(owner,self.closed)
        self.assertEqual(self.r.sent,["lost","other"])
        self.assertTrue(self.db.reconcile(record,"turn-lost",self.clock))
        lane="resume:"+str(target)
        self.e._retire_idle_lane(lane)  # stale scheduler snapshot vs receipt worker
        self.assertNotIn(owner,self.closed)
        self.assertIs(self.e.client_for(lane),owner)
        self.turns["lost"]="completed"
        self.clock+=60
        self.e.step(); self.e.step()
        self.assertIn(owner,self.closed)
        self.assertEqual(self.r.sent,["lost","other"])

    def test_wrap_steers_two_resumes_on_their_exact_owner_clients(self):
        from ccc.closing import check
        Client=self.driver()
        self.add("first"); self.add("second")
        self.e.schedule(Client()); self.e.schedule(Client())
        quota=dict(state="active",account=self.db.get("account"),pool=self.db.get("pool"),
                   five_used=97,five_reset=self.clock+360,week_used=10)
        self.db.set(last_probe=self.clock,quota=quota,wrap_enabled=True,wrap_at=5)
        check(self.e,quota)
        self.assertEqual(len(self.steers),2)
        self.assertEqual(dict(self.steers),self.per_thread)
