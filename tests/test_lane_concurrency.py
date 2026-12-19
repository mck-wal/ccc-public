"""Targeted regression checks for schedule, dispatch, receipts and single-owner isolation."""
import unittest
from threading import Event,Thread
from unittest.mock import patch
from contextlib import contextmanager
from tests import test_engine as base
from ccc.rpc import ActiveWriterError
from ccc.store import DEFAULT
from ccc.receipt import NativeQueueMatch
class LaneAudit(unittest.TestCase):
    setUp,add=base.Tests.setUp,base.Tests.add
    def tearDown(self):
        self.e.stop.set()
        self.e.wake()
        base.Tests.tearDown(self)
    def pending(self,tid='same',native=True):
        jid=self.add(tid)
        self.assertTrue(self.db.change(jid,'wait',state='sending'))
        self.db.prepare_receipt(jid,tid,'old','continue',native_queue=native)
        if native:self.assertTrue(self.db.confirm_native_resume_queue(jid,tid,'old','q'+tid))
        else:self.assertTrue(self.db.change(jid,'sending',state='check'))
        return jid
    def test_conflicting_wait_head_never_blocks_unrelated_thread(self):
        a=self.add('same')
        b=self.db.add('same','continue',self.tmp.name,'gpt-6.2-sol','high',thread_id='same',turn_id='older')
        self.assertTrue(b)
        self.add('other')
        self.assertTrue(self.db.change(a,'wait',state='sending'))
        self.db.prepare_receipt(a,'same','old','continue',native_queue=True)
        self.assertTrue(self.db.confirm_native_resume_queue(a,'same','old','q'))
        for _ in range(4):
            self.e.schedule(self.r);self.clock+=25
        self.assertEqual(self.r.sent,[('other',DEFAULT)])
        self.assertEqual(self.db.receipt_status(a)['tries'],0)
    def test_stalled_resume_cannot_block_due_appointment(self):
        a=self.add('slow')
        b=self.add()
        entered,release,acted=Event(),Event(),Event()
        def slow(*args):
            entered.set();release.wait(2)
            raise ActiveWriterError('fake owner busy')
        orig=self.r.send_new
        def record(*args):
            res=orig(*args);acted.set()
            return res
        self.r.resume=slow; self.r.send_new=record
        worker=Thread(target=self.e.run)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertTrue(acted.wait(.45),'the due appointment waited on resume RPC')
        finally:
            release.set();self.e.stop.set();self.e.wake();worker.join(4)
            self.assertFalse(worker.is_alive())
    def test_stalled_resume_cannot_block_opening(self):
        self.add('slow')
        self.r.state='idle'
        entered,release,opened=Event(),Event(),Event()
        @contextmanager
        def dedicated():
            opened.set()
            yield self.r
        self.r.opening_connection=dedicated
        def slow(*args):
            entered.set();release.wait(2)
            raise ActiveWriterError('fake busy')
        self.r.resume=slow
        worker=Thread(target=self.e.run)
        worker.start()
        try:
            self.assertTrue(entered.wait(1))
            self.assertTrue(opened.wait(.45),'opening never entered its dedicated connection during resume preflight')
        finally:
            release.set();self.e.stop.set();self.e.wake();worker.join(4)
            self.assertFalse(worker.is_alive())
    def test_slow_dedicated_opening_does_not_hold_future_jobs(self):
        self.r.state='idle'
        started,release,ran=Event(),Event(),Event()
        @contextmanager
        def dedicated():
            started.set();release.wait(2)
            yield self.r
        self.r.opening_connection=dedicated
        orig=self.r.send_new
        def record(*args):
            res=orig(*args)
            if len(self.r.sent)==2:ran.set()
            return res
        self.r.send_new=record
        worker=Thread(target=self.e.run)
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            self.r.state='active';self.add('r');self.add();self.e.wake()
            self.assertTrue(ran.wait(.45),'opening preflight held other jobs')
        finally:
            release.set();self.e.stop.set();self.e.wake();worker.join(4)
            self.assertFalse(worker.is_alive())
    def test_reconcile_between_selection_and_send_claim(self):
        first=self.pending('submitted')
        second=self.add('other')
        self.e.owner='owner'
        self.e._async_receipts=True
        record=self.db.pending(self.clock)
        original=self.e.dispatch
        def raced(job):
            # The receipt worker finished while the scheduler was out of lock after selecting job two.
            with patch('ccc.receipt.find_native_queue',return_value=NativeQueueMatch('delivered',False)):
                self.assertTrue(self.e.recover_receipt(self.clock,record=record,expected_owner='owner'))
            original(job)
        self.e.dispatch=raced
        self.e.schedule(self.r)
        states={j['id']:j['state'] for j in self.db.jobs()}
        self.assertEqual(states[first],'running')
        if states[second]=='running':
            tracked=[]
            self.e.track=lambda j:tracked.append(j['id'])
            self.e.step()
            self.assertEqual(set(tracked),{first,second},'two running turns but only one is tracked')
    def test_slow_received_turn_must_not_block_ready_appointment(self):
        self.pending('delayed')
        self.add()
        self.e.owner='owner';self.e._async_receipts=True
        entered,release=Event(),Event()
        def find(*args,**kwargs):
            entered.set();release.wait(2)
            return NativeQueueMatch('delivered',False)
        with patch('ccc.receipt.find_native_queue',side_effect=find):
            try:
                self.e.step();self.assertTrue(entered.wait(1))
                self.assertEqual(self.r.sent,[('new','do')])
            finally:
                release.set()
                for t in list(self.e._receipt_threads.values()):t.join(2)
        self.assertEqual({j['state'] for j in self.db.jobs()},{'running'})
    def test_receipt_checks_must_not_overlap_send_claim_in_same_thread(self):
        first=self.add('same')
        second=self.db.add('same','n',self.tmp.name,'gpt-6.2-sol','high',thread_id='same',turn_id='older')
        self.assertTrue(self.db.change(first,'wait',state='sending'))
        self.db.prepare_receipt(first,'same','old','continue')
        self.assertTrue(self.db.change(first,'sending',state='check'))
        self.r.turn='older'
        self.e.schedule(self.r)
        self.assertFalse(self.r.sent)
        self.assertTrue(self.db.receipt_status(first))
    def test_two_pending_while_another_kind_is_running(self):
        first=self.pending('first')
        second=self.pending('second')
        third=self.add()
        assert self.db.change(third,'wait',state='sending')
        assert self.db.change(third,'sending',state='running',thread_id='new',turn_id='ongoing')
        self.e.owner='owner'
        self.e._async_receipts=True
        def find(rpc,tid,*args,**kwargs):return NativeQueueMatch('done-'+tid,False)
        with patch('ccc.receipt.find_native_queue',side_effect=find):
            self.e._begin_receipt_checks(self.clock,{'new'})
            for t in list(self.e._receipt_threads.values()):t.join(2)
            running={j['kind'] for j in self.db.jobs() if j['state']=='running'}
            self.e._begin_receipt_checks(self.clock,running)
            for t in list(self.e._receipt_threads.values()):t.join(2)
            self.assertIsNone(self.db.receipt_status(first))
            self.assertIsNone(self.db.receipt_status(second),'second native receipt not checked until first resumed task ends')
if __name__=='__main__':unittest.main(verbosity=2)
