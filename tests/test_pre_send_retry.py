import unittest
from tests import test_engine as base
from ccc.sessions import _call,LoadInterrupted
from unittest.mock import Mock


class PreSendRetry(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def _assert_retry_after(self, error_type):
        job = self.add("original", "original prompt")
        calls = []
        inspections = []
        inspect_thread = self.r.inspect_thread

        def record_inspection(rpc, tid):
            inspections.append(tid)
            return inspect_thread(rpc, tid)

        def resume(rpc, tid, turn, prompt, *args):
            calls.append((tid, turn, prompt))
            if len(calls) == 1:
                proxy=Mock()
                proxy.call.side_effect=error_type("temporary transport failure")
                _call(proxy,"thread/resume",{})
            return self.r.send_new(rpc, tid, prompt, *args)

        self.r.inspect_thread = record_inspection
        self.r.resume = resume

        self.e.step()

        row = self.db.jobs()[0]
        self.assertEqual(row["state"], "wait")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["due"], self.clock + 40)
        self.assertIsNone(self.db.receipt_status(job))
        self.assertFalse(self.r.sent)
        self.assertEqual(calls, [("original", "old", "original prompt")])
        self.assertIsNone(self.r.before_turn)

        previous_inspections = len(inspections)
        self.clock += 40
        self.e.step()

        self.assertGreater(len(inspections), previous_inspections)
        self.assertEqual(inspections[-1], "original")
        self.assertEqual(
            calls,
            [
                ("original", "old", "original prompt"),
                ("original", "old", "original prompt"),
            ],
        )
        self.assertEqual(self.r.sent, [("original", "original prompt")])

    def test_connection_error_before_before_turn_is_retried_once(self):
        self._assert_retry_after(ConnectionError)

    def test_timeout_before_before_turn_is_retried_once(self):
        self._assert_retry_after(TimeoutError)

    def test_user_advanced_thread_stops_retry(self):
        job = self.add("original", "original prompt")
        calls = []

        def resume(rpc, tid, turn, prompt, *args):
            calls.append((tid, turn, prompt))
            raise LoadInterrupted("temporary transport failure")

        self.r.resume = resume
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"], "wait")
        self.assertIsNone(self.db.receipt_status(job))
        self.assertFalse(self.r.sent)

        self.r.turn = "user-advanced"
        self.clock += 40
        self.e.step()

        row = self.db.jobs()[0]
        self.assertEqual(row["state"], "stop")
        self.assertEqual(calls, [("original", "old", "original prompt")])
        self.assertFalse(self.r.sent)
        self.assertIsNone(self.db.receipt_status(job))

    def test_permission_error_still_requires_check(self):
        job = self.add("original", "original prompt")

        def refused(*args):
            raise PermissionError("sensitive detail")

        self.r.resume = refused
        self.e.step()

        row = self.db.jobs()[0]
        self.assertEqual(row["state"], "check")
        self.assertIn("未发送", row["note"])
        self.assertNotIn("sensitive detail", repr(self.db.timeline(job)))
        self.assertFalse(self.db.receipt_status(job))
        self.assertFalse(self.r.sent)

    def test_timeout_after_before_turn_is_not_retried(self):
        job = self.add()
        calls = []

        def fail_after_reservation(rpc, *args):
            calls.append(args)
            rpc.before_turn()
            raise TimeoutError("sensitive detail")

        self.r.send_new = fail_after_reservation
        self.e.step()

        row = self.db.jobs()[0]
        self.assertEqual(row["state"], "check")
        self.assertIn("未确认", row["note"])
        self.assertNotIn("sensitive detail", row["note"])
        self.assertTrue(self.db.receipt_status(job))
        self.assertEqual(row["attempts"], 0)
        self.assertIsNone(self.r.before_turn)

        self.clock += 100
        self.e.step()
        self.assertEqual(len(calls), 1)

