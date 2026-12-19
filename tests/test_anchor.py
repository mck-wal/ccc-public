import unittest

from tests import test_engine as engine_tests


class AnchorTests(unittest.TestCase):
    setUp = engine_tests.Tests.setUp
    tearDown = engine_tests.Tests.tearDown

    def prepare(self):
        self.r.state = "idle"

    def schedule(self):
        self.e.schedule(self.r)

    def test_failure_before_callback_can_retry_after_delay(self):
        self.prepare()
        attempts = []
        sent = []

        def trigger(probe, before_send=None):
            attempts.append(probe)
            if len(attempts) == 1:
                raise RuntimeError("failed before before_send")
            if before_send is not None:
                before_send()
            self.r.anchors+=1
            sent.append(probe)
            return {"thread_id": "timer", "turn_id": "t"}

        self.r.trigger = trigger
        self.schedule()
        self.assertIsNone(self.db.get("last_anchor") or None)
        self.assertEqual(self.e.next_opening, self.clock+120)
        self.clock += 119
        self.e.step()
        self.assertEqual(len(attempts),1)
        self.clock += 1
        self.schedule()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(sent), 1)

    def test_timeout_after_callback_keeps_anchor_and_prevents_duplicate(self):
        self.prepare()
        attempts = []
        sent = []

        def trigger(probe, before_send=None):
            attempts.append(probe)
            if before_send is not None:
                before_send()
            sent.append(probe)
            raise TimeoutError("response timed out after send")

        self.r.trigger = trigger
        self.schedule()
        anchor = self.db.get("last_anchor") or None
        self.assertIsNotNone(anchor)
        self.assertEqual(len(sent), 1)

        self.clock += 3600
        self.schedule()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(self.db.get("last_anchor") or None, anchor)

    def test_active_quota_before_callback_does_not_send_or_reserve(self):
        self.prepare()
        sent = []

        def trigger(probe, before_send=None):
            self.r.state = "active"
            allowed = before_send() if before_send is not None else True
            if allowed is not False:
                self.r.anchors+=1
            sent.append(probe)
            return {"thread_id": "timer", "turn_id": "t"}

        self.r.trigger = trigger
        self.schedule()
        self.assertEqual(sent, [])
        self.assertIsNone(self.db.get("last_anchor") or None)
