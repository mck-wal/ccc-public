import copy
import unittest

from ccc.event_filter import scheduler_event


class SchedulerEventTests(unittest.TestCase):
    def test_failed_turn_is_sanitized_without_mutating_input(self):
        event = {"method": "turn/completed", "params": {"threadId": "t", "turn": {"id": "a", "status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded", "message": "secret"}, "items": ["secret"]}}}
        original = copy.deepcopy(event)
        expected = copy.deepcopy(event)
        expected["params"]["turn"].pop("items")
        expected["params"]["turn"]["error"].pop("message")
        self.assertEqual(scheduler_event(event), expected)
        self.assertEqual(event, original)

    def test_rate_limit_update_has_empty_params(self):
        self.assertEqual(scheduler_event({"method": "account/rateLimits/updated", "params": {"secret": 1}}), {"method": "account/rateLimits/updated", "params": {}})

    def test_unrelated_or_invalid_events_are_ignored(self):
        for method in ("item", "agentMessage", "delta"):
            with self.subTest(method=method):
                self.assertIsNone(scheduler_event({"method": method, "params": {}}))
        self.assertIsNone(scheduler_event({"method": "turn/completed", "params": {"turn": {"status": "failed"}}}))
        for params in (None, [], "invalid"):
            with self.subTest(params=params):
                self.assertIsNone(scheduler_event({"method": "turn/completed", "params": params}))
