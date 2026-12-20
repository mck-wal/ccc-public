import hashlib
import tempfile
import unittest
from pathlib import Path
from ccc.detect import Watch

from ccc import sessions
from ccc.engine import Engine
from ccc.original_appointment import book, booking_client
from ccc.rpc import ActiveWriterError,TransportError
from ccc.store import Store
from ccc.task_display import task_kind

OWNER="private-test-account"
KEY=hashlib.sha256(OWNER.encode()).hexdigest()[:16]
TID="original-thread"
PREV="original-completed"
NEW="new-turn"
MODEL="gpt-6.2-astra"
DUE=1800000055


class Wire:
    def __init__(self,cwd):
        self.cwd=cwd
        self.prev=PREV
        self.counters=[15,30]
        self.status="completed"
        self.owner=OWNER
        self.queue=[]
        self.calls=[]
        self.writes=[]
        self.before_turn=None
        self.saved_permissions=({"type":"disabled"},"never")
        self.writer_locked=False
        self.lose=False
        self.successor_on_resume=False

    def Rpc(self,**kw): return self
    def __enter__(self): return self
    def __exit__(self,*exc): pass
    def supports_owner_queue(self): return True

    def call(self,name,params=None,**kw):
        self.calls.append(name)
        if name=="account/read": return {"account":{"type":"chatgpt"}}
        if name=="account/rateLimits/read":
            a,b=self.counters
            return {"accountId":self.owner,"ordinaryUsageAllowed":True,"rateLimitsByLimitId":{
                "codex":{"primary":{"windowDurationMins":300,"usedPercent":a},
                         "secondary":{"windowDurationMins":10080,"usedPercent":b}}}}
        if name=="thread/read":
            return {"thread":{"id":TID,"model":MODEL,"reasoningEffort":"high","cwd":self.cwd}}
        if name=="thread/turns/list":
            return {"data":[{"id":self.prev,"status":self.status,"items":[]}]}
        if name=="thread/queue/list":
            return {"data":self.queue,"nextCursor":None}
        if name=="thread/resume":
            if self.writer_locked: raise ActiveWriterError("active")
            if self.successor_on_resume: self.prev="advanced"
            return {"thread":{"id":TID,"model":MODEL,"cwd":self.cwd},
                    "sandbox":{"type":"dangerFullAccess"},"approvalPolicy":"never","approvalsReviewer":"user",
                    "activePermissionProfile":None,"model":MODEL,"reasoningEffort":"high","cwd":self.cwd}
        if name=="turn/start":
            self.writes.append(params.copy())
            if self.lose: raise TransportError("lost after sending")
            return {"turn":{"id":NEW,"status":"inProgress"}}
        raise AssertionError(name)


class OriginalAppointments(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"ccc.sqlite3"
        self.s=Store(self.path)
        self.w=Wire(self.tmp.name)
        self.s.set(account=KEY,queue=True,recovery=False)
        self.clock=DUE
        self.e=Engine(self.s,self.w,None,sessions,lambda:self.clock)
        self.e.owner=OWNER
        self.e.watch=Watch()
        self.e.watch.permissions=lambda tid,owner:({"type":"disabled"},"never")
        self.e.probe=lambda rpc: {"state":"active","account":KEY,"pool":"codex"}
        self.e.external_resume=lambda *args:False

    def tearDown(self):
        self.e.release()
        self.s.close()
        self.tmp.cleanup()

    def book(self,**kwargs):
        args=dict(thread_id=TID,expected_turn_id=PREV,title="Research",prompt="only once",
                  not_before=DUE,watch=self.e.watch)
        args.update(kwargs)
        with booking_client(self.path) as writer:
            return book(writer,self.w,**args)

    def row(self): return self.s.jobs()[0]
    def dispatch(self): self.e.dispatch(self.row())

    def test_book_only_then_once_with_sender_receipt_and_no_new_session(self):
        jid=self.book()
        self.assertEqual(task_kind(self.row()),"原会话预约")
        self.assertEqual(self.row()["account"],KEY)
        self.assertEqual(self.row()["followup_due"],DUE)
        self.assertTrue(all(name.endswith(("/read","/list")) for name in self.w.calls))
        self.assertIsNone(self.book())
        self.clock-=1
        self.dispatch()
        self.assertEqual(self.row()["state"],"wait")
        self.clock+=1
        self.dispatch()
        self.dispatch()
        self.assertEqual((self.row()["id"],self.row()["state"],self.row()["turn_id"]),(jid,"running",NEW))
        self.assertEqual(len(self.w.writes),1)
        req=self.w.writes[0]
        self.assertTrue(req["clientUserMessageId"])
        self.assertEqual((req["threadId"],req["model"],req["effort"],req["cwd"]),(TID,MODEL,"high",self.tmp.name))
        self.assertEqual(req["input"],[{"type":"text","text":"only once"}])
        self.assertFalse("thread/start" in self.w.calls or "thread/queue/add" in self.w.calls)
        self.assertEqual(self.s.db.execute("select count(*) from restores").fetchone()[0],0)

    def test_another_booking_client_does_not_recover_live_sending_jobs(self):
        self.book()
        self.assertTrue(self.s.change(self.row()["id"],"wait",state="sending"))
        with booking_client(self.path) as live: self.assertEqual(live.jobs()[0]["state"],"sending")
        self.assertEqual(self.row()["state"],"sending")

    def test_unrecognized_database_is_not_created_or_migrated(self):
        path=Path(self.tmp.name)/"absent.sqlite"
        with self.assertRaises(Exception),booking_client(path): pass
        self.assertFalse(path.exists())

    def test_stale_blocked_or_held_threads_are_not_sent(self):
        self.book()
        self.w.prev="manual"
        self.dispatch()
        self.assertEqual(self.row()["state"],"stop")
        self.assertFalse(self.w.writes)

    def test_manual_successor_during_recheck_does_not_send(self):
        self.book()
        self.w.successor_on_resume=True
        self.dispatch()
        self.assertFalse(self.w.writes)
        self.assertEqual(self.row()["submission"],"not_sent")

    def test_occupied_desktop_never_uses_quota_only_native_fallback(self):
        self.book()
        self.w.writer_locked=True
        self.dispatch()
        self.assertEqual((self.row()["state"],self.row()["submission"]),("wait","not_sent"))
        self.assertNotIn("thread/queue/add",self.w.calls)
        self.assertFalse(self.w.writes)

    def test_final_gate_checks_both_quota_limits(self):
        self.book()
        for pair in ((100,0),(0,100)):
            self.w.counters=pair
            self.dispatch()
            self.assertEqual((self.row()["state"],self.row()["submission"]),("wait","not_sent"))
        self.assertFalse(self.w.writes)

    def test_bad_account_at_booking_or_in_final_gate_rejected(self):
        self.w.owner="another"
        with self.assertRaises(PermissionError): self.book()
        self.w.owner=OWNER
        self.book()
        self.w.owner="another"
        self.dispatch()
        self.assertFalse(self.w.writes)

    def test_refuse_noncompleted_or_wrong_anchor_or_native_backlog_at_booking(self):
        for status in ("inProgress","failed","interrupted"):
            self.w.status=status
            with self.assertRaises(ValueError): self.book()
        self.w.status="completed"
        with self.assertRaises(ValueError): self.book(expected_turn_id="other")
        self.w.queue=[{"id":"user-queued"}]
        with self.assertRaises(ValueError): self.book()
        self.assertFalse(self.s.jobs())

    def test_manual_native_backlog_appearing_after_booking_is_preserved(self):
        self.book()
        self.w.queue=[{"id":"user-queued"}]
        self.dispatch()
        self.assertFalse(self.w.writes)
        self.assertEqual(self.row()["submission"],"not_sent")
        self.assertFalse(any(name in self.w.calls for name in ("thread/queue/add","thread/queue/remove")))

    def test_unknown_send_is_not_retried_on_restart_or_new_booking(self):
        self.book()
        self.w.lose=True
        self.dispatch()
        self.assertEqual((self.row()["state"],self.row()["submission"]),("check","unknown"))
        self.s.close()
        self.s=Store(self.path)
        self.e.s=self.s
        self.dispatch()
        self.assertIsNone(self.book())
        self.assertEqual(len(self.w.writes),1)
        pending=self.s.pending(self.clock)
        self.assertTrue(self.s.reconcile(pending,NEW,self.clock))
        self.assertEqual(self.s.db.execute("select count(*) from restores").fetchone()[0],0)

    def test_postsend_interruption_does_not_resubmit_appointment(self):
        self.book()
        self.dispatch()
        self.e.finish(self.row(),"quota",NEW)
        self.assertEqual(self.row()["state"],"stop")
        self.dispatch()
        self.assertEqual(len(self.w.writes),1)

    def test_new_authentic_quota_failure_after_booking_can_be_enrolled_separately(self):
        self.book()
        self.dispatch()
        self.e.finish(self.row(),"quota",NEW)
        jid=self.s.add("genuine quota failure","",self.tmp.name,MODEL,"high",thread_id=TID,turn_id=NEW)
        self.assertIsNotNone(jid)
        second=self.s.jobs()[1]
        self.assertFalse(second["followup_due"])
        self.assertEqual(second["prompt"],"")  # usual resume template; do not replay the research prompt
        self.assertIsNone(self.s.add("duplicate","",self.tmp.name,MODEL,"high",thread_id=TID,turn_id=NEW))

    def test_explicit_booking_uses_appointment_switch_and_due_not_auto_recovery(self):
        self.book()
        self.s.set(queue=False,recovery=True)
        self.dispatch()
        self.assertFalse(self.w.writes)
        self.s.set(queue=True,recovery=False)
        self.s.change(self.row()["id"],"wait",due=0)
        self.clock=DUE-1
        self.dispatch()
        self.assertFalse(self.w.writes)

    def test_automatic_resume_remains_strict(self):
        with self.assertRaisesRegex(ValueError,"quota interruption"):
            sessions.resume(self.w,TID,PREV,"continue",MODEL,"high",self.tmp.name)
        self.assertFalse(self.w.writes)

    def test_blank_edit_not_silently_replaced_by_default(self):
        self.book()
        with self.assertRaises(ValueError): self.s.edit(self.row()["id"],prompt="  ")
