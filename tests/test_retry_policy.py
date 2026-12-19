from unittest import TestCase
from unittest.mock import Mock
from tests import test_engine as base
from ccc.retry_policy import decision,limit


class RetryPolicy(TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_validation_and_bounds(self):
        self.assertEqual(limit(" 12 "),12)
        for value in ("-1","٢","2.0","21"," ","9"*5000):
            with self.assertRaises(ValueError):
                limit(value)
        self.assertEqual(decision(10000,0,True),(False,1800))
        self.assertEqual(decision(10000,0,False),(False,600))
        self.assertEqual(decision(1,1,False),(False,40))
        self.assertEqual(decision(2,1,False),(True,0))

    def test_retry_only_before_submit(self):
        self.db.set(retry_limit=1,timer=False)
        self.add()
        self.e.connect=Mock(side_effect=ConnectionError)
        self.e.step()
        job=self.db.jobs()[0]
        self.assertEqual((job["state"],job["due"]),("wait",self.clock+40))
        self.clock+=41
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.assertFalse(self.r.sent)

    def test_lowering_limit_does_not_release_paused_jobs(self):
        jid=self.add()
        self.db.change(jid,"wait",attempts=4)
        self.db.set(retry_limit=2)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.db.set(retry_limit=0)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.assertTrue(self.db.action(jid,"wait"))
        self.assertEqual(self.db.jobs()[0]["attempts"],0)
