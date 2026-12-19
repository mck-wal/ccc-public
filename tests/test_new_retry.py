import unittest
from tests import test_engine as base
from ccc.sessions import LoadInterrupted

class NewRetry(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_connection_error_before_turn_reuses_empty_session_once(self):
        job=self.add()
        def fail_before_turn(rpc,*args):
            raise LoadInterrupted("sensitive detail")
        self.r.send_new=fail_before_turn
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual(row["state"],"wait")
        self.assertEqual(row["thread_id"],"new")
        self.assertFalse(self.db.receipt_status(job))
        self.assertEqual(self.r.live,["new"])
        self.assertIsNone(self.r.before_turn)

        del self.r.send_new
        self.clock+=41
        self.r.turn=None
        self.r.status="empty"
        self.e.step()
        self.assertEqual(self.r.live,["new"])
        self.assertEqual(self.r.sent,[("new","do")])

    def test_connection_error_then_nonempty_session_is_not_sent(self):
        self.add()
        def fail_before_turn(rpc,*args):
            raise LoadInterrupted("sensitive detail")
        self.r.send_new=fail_before_turn
        self.e.step()
        self.assertEqual(self.r.live,["new"])

        del self.r.send_new
        self.clock+=41
        self.r.turn="existing-turn"
        self.r.status="completed"
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertEqual(self.r.live,["new"])
        self.assertFalse(self.r.sent)

    def test_create_timeout_with_unknown_result_requires_check_and_is_not_retried(self):
        def timeout(*args):
            self.r.live.append("new")
            raise TimeoutError("sensitive detail")
        self.add()
        self.r.create=timeout
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual(row["state"],"check")
        self.assertFalse(self.r.sent)
        self.assertEqual(self.r.live,["new"])

        self.clock+=900
        self.e.step()
        self.assertEqual(self.r.live,["new"])
        self.assertFalse(self.r.sent)
