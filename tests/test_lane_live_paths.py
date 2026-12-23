"""Additional checks with an Rpc subclass to exercise production worker branches."""
import unittest,time
from hashlib import sha256
from threading import Event, Thread
from types import SimpleNamespace
from contextlib import contextmanager
from tests import test_engine as base
from tests.test_quota import usage_reply
from ccc.rpc import Rpc, ActiveWriterError
from ccc.engine import Engine

class Local(Rpc):
    def __init__(self,isolated=False):
        super().__init__(isolated=isolated)
        self.quota=usage_reply(account_id="owner",five=2,week=10)
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def next_event(self,timeout):return None
    def call(self,method,*args,**kwargs):
        if method=="account/rateLimits/read":return self.quota
        raise RuntimeError("test does not implement "+method)

class LivePaths(unittest.TestCase):
    setUp,add=base.Tests.setUp,base.Tests.add
    def tearDown(self):
        self.e.stop.set()
        self.e.wake()
        base.Tests.tearDown(self)
    def prepare(self):
        self.r.Rpc=Local
        self.e.owner="owner"
        account=sha256(b"owner").hexdigest()[:16]
        self.r.acct=account
        self.db.set(account=account)
        self.e._async_jobs=True
        self.e._async_receipts=True
        self.e.next_sections=self.clock+200
        self.e.sections_owner=account
        self.e.next_catalog=self.clock+200
        self.e.snap=dict(account=account,pool="codex",state="active")
        self.e.next_read=self.clock+30
        return Local(isolated=True)
    @unittest.skipUnless(__import__("os").name=="nt","Windows package layout")
    def test_unknown_windows_build_exposes_compatibility_without_enabling_queue(self):
        from pathlib import Path
        client=Local()
        client._started=True
        for version,allowed in (("26.1215.2850.0",True),("26.1215.5372.0",True),("26.1218.6710.0",True),
                                 ("26.1215.8310.0",False),("26.1218.9999.0",False)):
            with self.subTest(version=version):
                client.exe=Path(f"D:/WindowsApps/OpenAI.Codex_{version}_x64__8wekyb3d8bbwe/app/resources/codex.exe")
                self.assertEqual(client.supports_owner_queue(),allowed)
                self.assertEqual(client.unverified_owner_queue_build(),"" if allowed else version)

    def test_concurrent_refresh_does_not_turn_healthy_resume_into_manual_check(self):
        probe=self.prepare()
        self.add('res')
        reached,allow,holding,released=Event(),Event(),Event(),Event()
        orig=self.r.read
        def quota(reader,pool):
            if reached.is_set():
                holding.set();released.wait(3)
            return orig(reader,pool)
        def submit(rpc,tid,prev,prompt,*opts):
            reached.set();allow.wait(2)
            rpc.before_turn()
            return self.r.send_new(rpc,tid,prompt,*opts)
        self.r.resume=submit
        self.r.read=quota
        worker=Thread(target=self.e.dispatch,args=(self.db.jobs()[0],))
        observer=Thread(target=self.e.probe,args=(probe,))
        try:
            worker.start();self.assertTrue(reached.wait(1))
            observer.start();self.assertTrue(holding.wait(1))
            allow.set();worker.join(.6)
        finally:
            released.set();allow.set();observer.join(3);worker.join(3)
        self.assertFalse(worker.is_alive())
        row=self.db.jobs()[0]
        self.assertEqual(row["state"],"running",row["note"])
        self.assertEqual(len(self.r.sent),1)
    def test_slow_external_resume_check_cannot_block_due_appointment_or_opening(self):
        probe=self.prepare()
        self.r.state='idle'
        self.add('res')
        self.add()
        blocked,freed,appointment,opening=Event(),Event(),Event(),Event()
        @contextmanager
        def dedicated():
            opening.set()
            yield Local(isolated=True)
        self.r.opening_connection=dedicated
        oldinspect=self.r.inspect_thread
        def inspect(client,tid):
            if client.isolated:
                blocked.set();freed.wait(2)
            return oldinspect(client,tid)
        self.r.inspect_thread=inspect
        def resumed(*args):
            raise ActiveWriterError('fixture')
        self.r.resume=resumed
        oldsend=self.r.send_new
        def submit(*args):
            appointment.set();return oldsend(*args)
        self.r.send_new=submit
        task=Thread(target=self.e.schedule,args=(probe,))
        try:
            task.start()
            # Eliminating this redundant check entirely is also valid.
            self.assertTrue(appointment.wait(.55),'appointment never reached its send while external resume check was blocked')
            self.assertTrue(opening.wait(.55) or self.e.business_admitted_until>self.clock,'opening preflight did not make progress')
        finally:
            freed.set();task.join(3);self.e.stop.set();self.e.release()
    def test_last_minute_weekly_block_prevents_both_submissions(self):
        probe=self.prepare()
        self.add('resume');self.add()
        sent=[]
        def submit(client,tid,prompt,*args):
            client.quota=usage_reply(account_id='owner',five=3,week=100)
            client.before_turn();sent.append(tid)
            return dict(thread_id=tid,turn_id='accepted')
        self.r.send_new=submit
        for j in self.db.jobs():self.e.dispatch(j)
        self.assertEqual(sent,[])
        self.assertEqual({(j['state'],j['submission']) for j in self.db.jobs()},{('wait','not_sent')})
        self.assertFalse(self.db.pending(self.clock))
if __name__=='__main__':unittest.main(verbosity=2)
