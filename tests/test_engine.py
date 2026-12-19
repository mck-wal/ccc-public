import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from ccc.store import Store,DEFAULT
from ccc.engine import Engine
from ccc.detect import candidate

class Driver:
    def __init__(self):
        self.acct="a"
        self.state="active"
        self.status="quota"
        self.turn="old"
        self.sent=[]
        self.anchors=0
        self.live=[]
    def Rpc(self,isolated=False):
        return self
    def __enter__(self):
        return self
    def __exit__(self,*args):
        pass
    def call(self,*args):
        return {"accountId":"owner"}
    def read(self,rpc,pool):
        rpc.call("account/rateLimits/read")
        return dict(account=self.acct,pool=pool,state=self.state,five_reset=1810000000,
                    retry_at=1800000300 if self.state=="blocked" else None)
    def trigger(self,rpc,before_send=None):
        if before_send is not None:
            before_send()
        self.anchors+=1
        return {"thread_id":"timer","turn_id":"t"}
    def next_event(self,timeout):
        return {"method":"turn/completed","params":{"threadId":"timer","turn":{"id":"t","status":"completed"}}} if self.anchors else None
    def inspect_thread(self,rpc,tid):
        return dict(status=self.status,turn_id=self.turn)
    def create(self,*args):
        self.live.append("new")
        return "new"
    def send_new(self,rpc,tid,prompt,*args):
        self.sent.append((tid,prompt))
        return dict(thread_id=tid,turn_id="t2")
    def resume(self,rpc,tid,turn,prompt,*args):
        return self.send_new(rpc,tid,prompt,*args)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"jobs.sqlite"
        self.db=Store(self.path)
        self.r=Driver()
        self.clock=1800000000
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.clock)
        self.db.set(queue=True,recovery=True,timer=True,account="a")
        self.e.watch=SimpleNamespace(scan=lambda *a:None)
    def tearDown(self):
        self.e.release()
        self.db.close()
        self.tmp.cleanup()
    def add(self,tid="",prompt=""):
        return self.db.add("test",prompt if tid else "do",self.tmp.name,"gpt-6.2-sol","high",
                           thread_id=tid,turn_id="old" if tid else "")
    def test_resume_and_appointment_can_both_start_on_active_quota(self):
        appointment=self.add()
        resume=self.add("original")
        self.assertIsNone(self.add("original"))
        self.e.step()
        self.assertEqual(self.r.sent,[("original",DEFAULT),("new","do")])
        self.assertEqual({j["id"]:j["state"] for j in self.db.jobs()},
                         {appointment:"running",resume:"running"})
        self.assertFalse(self.r.anchors)

    def test_cooling_resumes_and_future_appointment_do_not_block_opening(self):
        ids=[self.add("original1"), self.add("original2")]
        self.db.add("fixture","do",self.tmp.name,"gpt-6.2-sol","low",due=self.clock+60)
        for jid in ids:
            self.assertTrue(self.db.change(jid,"wait",state="sending"))
            record=next(j for j in self.db.jobs() if j["id"]==jid)
            self.assertIsNotNone(self.db.defer_active_writer(record,self.clock,(5,10,20,40,80)))
        self.r.state="idle"
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)
        self.assertFalse(self.r.sent)

    def test_opening_without_terminal_does_not_block_other_lanes(self):
        self.r.next_event=lambda timeout:None
        self.r.state="idle"
        new=self.add()
        resume=self.add("original")
        for jid in (new,resume):
            self.assertTrue(self.db.change(jid,"wait",due=self.clock+2))
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)
        self.assertEqual(self.r.sent,[])  # short shared admission guard only
        self.assertIsNotNone(self.e._opening_work)
        self.clock+=4
        self.e.schedule(self.r)
        self.assertEqual(self.r.sent,[("original",DEFAULT),("new","do")])
        self.assertEqual({j["id"]:j["state"] for j in self.db.jobs()},
                         {new:"running",resume:"running"})
        self.assertEqual(self.r.anchors,1)
        self.assertIsNotNone(self.e._opening_work)

    def test_dedicated_opening_preflight_cannot_hold_either_job_lane(self):
        from contextlib import contextmanager
        from threading import Event
        started,unblock=Event(),Event()
        @contextmanager
        def dedicated():
            started.set()
            if not unblock.wait(10):
                raise RuntimeError("fixture never released opening")
            yield self.r
        self.r.opening_connection=dedicated
        self.r.state="idle"
        self.e.schedule(self.r)
        try:
            self.assertTrue(started.wait(2))
            new=self.add()
            resume=self.add("original")
            self.r.state="active"
            self.e.schedule(self.r)
            self.assertEqual({j["id"]:j["state"] for j in self.db.jobs()},
                             {new:"running",resume:"running"})
            self.assertIsNotNone(self.e._opening_thread)
        finally:
            self.e.stop.set()
            unblock.set()
            self.e.release()
        self.assertEqual(self.r.anchors,0)

    def test_slow_resume_receipt_cannot_hold_appointment_lane(self):
        from threading import Event
        old=self.add("original")
        self.assertTrue(self.db.change(old,"wait",state="sending"))
        self.db.prepare_receipt(old,"original","old","fixture",native_queue=True)
        self.assertTrue(self.db.change(old,"sending",state="check"))
        new=self.add()
        entered,unblock=Event(),Event()
        self.e._async_receipts=True
        def stuck_receipt(now,**kwargs):
            if kwargs.get("record"):
                entered.set()
                unblock.wait(10)
            return False
        self.e.recover_receipt=stuck_receipt
        try:
            self.e.step()
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.r.sent,[("new","do")])
            self.assertEqual({j["id"]:j["state"] for j in self.db.jobs()},
                             {old:"check",new:"running"})
        finally:
            self.e.stop.set()
            unblock.set()
            self.e.release()

    def test_opening_preflight_failure_does_not_stop_appointment(self):
        def fail(*_, **__):
            raise RuntimeError("fixture opening preflight")
        self.r.trigger=fail
        self.r.state="idle"
        jid=self.add()
        self.db.edit(jid,due=self.clock+1)
        self.e.schedule(self.r)
        self.assertGreater(self.e.next_opening,self.clock)
        self.clock+=2
        self.e.schedule(self.r)
        self.assertEqual(self.r.sent,[("new","do")])
        self.assertEqual(self.r.anchors,0)

    def test_unknown_blocked_no_send(self):
        self.add()
        for state in ("unknown","blocked"):
            self.r.state=state
            self.e.schedule(self.r)
        self.assertFalse(self.r.sent or self.r.anchors)
        self.r.state="active"
        self.clock+=301
        self.e.step()
        self.assertEqual(self.r.sent,[("new","do")])
    def test_account_mismatch(self):
        self.add()
        self.r.acct="b"
        with self.assertRaises(PermissionError):
            self.e.step()
        self.assertFalse(self.r.sent)
    def test_idle_once(self):
        self.r.state="idle"
        self.db.set(recovery=False)
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)
        self.r.state="active"
        read=self.r.read
        self.r.read=lambda rpc,pool:dict(read(rpc,pool),five_reset=self.clock+18000,five_used=1)
        self.e.schedule(self.r)
        self.assertIsNone(self.e.anchor)
    def test_pause(self):
        self.add()
        self.db.set(paused=True)
        self.r.state="idle"
        self.e.step()
        self.assertFalse(self.r.sent or self.r.anchors)
    def test_changed(self):
        self.add("tid")
        self.r.status="stopped"
        self.e.step()
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
    def test_requeue(self):
        self.add()
        self.e.step()
        self.r.turn="t2"
        self.clock+=16
        self.e.step()
        job=self.db.jobs()[0]
        self.assertEqual((job["kind"],job["state"],job["prompt"]),("resume","wait",""))
        self.assertIsNone(self.db.add("t","",self.tmp.name,"gpt-6.2-sol","high",thread_id="new",turn_id="t2"))
    def test_crash(self):
        job=self.add()
        self.db.change(job,"wait",state="sending")
        self.db.close()
        self.db=Store(self.path)
        self.assertEqual(self.db.jobs()[0]["state"],"check")
    def test_template(self):
        self.add("tid","custom")
        self.db.set(template="other")
        self.e.step()
        self.assertEqual(self.r.sent,[("tid","custom")])
    def test_stale_edit(self):
        job=self.add()
        stale=self.db.jobs()[0]
        self.db.edit(job,prompt="new")
        self.e.dispatch(stale)
        self.assertFalse(self.r.sent)
    def test_queue(self):
        a,b=self.add(),self.add()
        self.db.action(b,"up")
        self.assertEqual(self.db.jobs()[0]["id"],b)
        self.db.action(b,"pause")
        self.db.action(a,"cancel")
        self.e.step()
        self.assertFalse(self.r.sent)
    def test_uncertain(self):
        self.add()
        self.r.send_new=lambda *a:(_ for _ in ()).throw(TimeoutError())
        self.e.step()
        self.e.schedule(self.r)
        self.assertEqual(self.r.live,["new"])
        self.assertEqual(self.db.jobs()[0]["state"],"check")
    def test_disconnected(self):
        self.add("tid")
        self.r.inspect_thread=lambda *a:(_ for _ in ()).throw(ConnectionError())
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"wait")
        self.assertGreater(self.db.jobs()[0]["due"],self.clock)
        self.r.inspect_thread=lambda *a:dict(turn_id="old",status="quota")
        self.clock+=100
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
    def test_event(self):
        f=self.path.with_suffix(".jsonl")
        def emit(kind,**params):
            with f.open("a") as h:
                h.write(json.dumps(dict(type="event_msg",payload=dict(type=kind,**params)))+"\n")
        emit("task_started")
        emit("token_count",rate_limits={"limit_id":"codex","primary":{"used_percent":100,"resets_at":self.clock+100}})
        emit("task_complete",completed_at=self.clock,turn_id="q",error={"codex_error_info":"usage_limit_exceeded"})
        self.assertEqual(candidate(f,self.clock-1),("q",self.clock+100))
        emit("turn_aborted")
        self.assertIsNone(candidate(f,self.clock-1))
