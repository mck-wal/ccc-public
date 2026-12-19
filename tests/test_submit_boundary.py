import unittest
from tests import test_engine as base

class SubmitBoundary(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_pause_during_resume(self):
        job=self.add("original")
        def stop(rpc,*args):
            self.db.set(paused=True)
            rpc.before_turn()
            self.fail("request should not start")
        self.r.resume=stop
        self.e.step()
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]["state"],"wait")
        self.assertIsNone(self.db.receipt_status(job))
        self.assertIsNone(self.r.before_turn)

    def test_permission_check_before_any_send(self):
        job=self.add("original")
        def refused(*a):
            raise PermissionError("sensitive detail")
        self.r.resume=refused
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual(row["state"],"check")
        self.assertIn("未发送",row["note"])
        self.assertNotIn("sensitive detail",repr(self.db.timeline(job)))
        self.assertFalse(self.db.receipt_status(job))

    def test_timeout_after_reservation_is_not_a_safe_retry(self):
        job=self.add()
        def fail(rpc,*args):
            rpc.before_turn()
            raise TimeoutError("sensitive detail")
        self.r.send_new=fail
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual(row["state"],"check")
        self.assertIn("未确认",row["note"])
        self.assertNotIn("sensitive detail",row["note"])
        self.assertTrue(self.db.receipt_status(job))
        self.assertEqual(row["attempts"],0)
        self.assertIsNone(self.r.before_turn)
