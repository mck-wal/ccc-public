from tests import test_engine as base
from ccc.store import Store
import unittest

class Pending(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add
    def start(self):
        j=self.add("tid")
        self.db.change(j,"wait",state="sending")
        self.nonce=self.db.prepare_receipt(j,"tid","old","hello")
        return j
    def test_restart(self):
        j=self.start()
        self.db.close()
        self.db=Store(self.path)
        r=self.db.pending(self.clock)
        self.assertEqual(r["nonce"],self.nonce)
        self.assertFalse(self.db.reconcile(r,None,self.clock))
        self.assertFalse(self.db.pending(self.clock+1))
        self.assertTrue(self.db.reconcile(r,"new",self.clock+35))
        self.assertFalse(self.db.reconcile(r,"new",self.clock+36))
        self.assertEqual(self.db.jobs()[0]["sent"],"hello")
        self.assertEqual(self.db.recoveries(0),{"已启动":1})
    def test_cancel(self):
        j=self.start()
        self.db.change(j,'sending',state='check')
        record=self.db.pending(self.clock)
        self.assertFalse(self.db.action(j,'cancel'))
        self.assertTrue(self.db.reconcile(record,"new",self.clock))
        self.assertEqual(self.db.jobs()[0]["state"],"running")
    def test_existing(self):
        j=self.start()
        self.db.change(j,"sending",state="check")
        self.assertIsNone(self.db.add('dup','',self.tmp.name,'m','high',thread_id='tid',turn_id='new'))
        r=self.db.pending(self.clock)
        self.db.reconcile(r,'new',self.clock)
        self.db.change(j,"running",state="done")
        self.assertEqual(self.db.recoveries(0),{"轮次结束":1})
    def test_normal(self):
        j=self.start()
        self.db.change(j,"sending",state="running",turn_id="new")
        self.assertFalse(self.db.pending(self.clock))
    def test_unrelated_account(self):
        j=self.start()
        self.db.change(j,"sending",state="check")
        self.e.owner="different"
        self.assertFalse(self.e.recover_receipt(self.clock))
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertIsNone(self.e.owner)
    def test_wrong_turn(self):
        j=self.start()
        self.db.change(j,"sending",state="check")
        record=self.db.pending(self.clock)
        self.assertFalse(self.db.reconcile(record,"old",self.clock))
        self.assertEqual(self.db.jobs()[0]["state"],"check")
