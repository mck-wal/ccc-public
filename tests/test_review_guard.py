from tests import test_chain as base
from tests.test_chain import legacy_jobs
from ccc.store import Store
import unittest


class Guard(unittest.TestCase):
    setUp=base.Chain.setUp
    tearDown=base.Chain.tearDown
    rows=base.Chain.rows

    def test_cannot_bypass_using_edit_pause_or_restart(self):
        a,b=legacy_jobs(self.db,self.rows(),review=True)
        self.db.change(a,"wait",state="running")
        self.db.change(a,"running",state="done")
        self.db.action(b,"pause")
        self.db.action(b,"wait")
        with self.assertRaises(ValueError):
            self.db.edit(b,parent_id=0)
        self.db.close()
        self.db=Store(self.path)
        self.e.s=self.db
        self.e.step()
        self.assertFalse(self.r.sent)
        self.assertTrue(self.db.approve_step(b,a))
        self.e.step()
        self.assertEqual(self.r.sent,[("new","two")])

    def test_approval_preserves_pause(self):
        a,b=legacy_jobs(self.db,self.rows(),review=True)
        self.db.change(a,"wait",state="running")
        self.db.change(a,"running",state="done")
        self.db.action(b,"pause")
        self.assertTrue(self.db.approve_step(b,a))
        self.assertEqual(self.db.jobs()[1]["state"],"pause")

    def test_cancelled_chain_never_released(self):
        a,b=legacy_jobs(self.db,self.rows(),review=True)
        self.db.action(b,"cancel")
        self.db.change(a,"wait",state="running")
        self.db.change(a,"running",state="done")
        self.assertFalse(self.db.approve_step(b,a))
