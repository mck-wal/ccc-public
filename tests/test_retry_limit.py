import unittest
from tests import test_engine as base


class RetryLimit(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def test_pauses_after_retry_limit_and_manual_wait_resets_attempts(self):
        self.db.set(network=True, retry_limit=1)
        jid = self.add()
        self.e.step()
        self.e.finish(dict(self.db.jobs()[0], attempts=1), "network", "t2")
        row = self.db.jobs()[0]
        self.assertEqual(row["state"], "pause")
        self.assertEqual(row["kind"], "resume")
        self.assertEqual(row["attempts"], 2)
        self.db.action(jid, "wait")
        self.assertEqual(self.db.jobs()[0]["attempts"], 0)

    def test_zero_retry_limit_is_unlimited(self):
        self.db.set(network=True, retry_limit=0)
        self.add()
        self.e.step()
        self.e.finish(dict(self.db.jobs()[0], attempts=5), "network", "t2")
        row = self.db.jobs()[0]
        self.assertNotEqual(row["state"], "pause")
        self.assertEqual(row["attempts"], 6)

    def test_quota_interruption_does_not_consume_retry(self):
        self.db.set(network=True, retry_limit=1)
        self.add()
        self.e.step()
        self.e.finish(dict(self.db.jobs()[0], attempts=0), "quota", "t2")
        self.assertEqual(self.db.jobs()[0]["attempts"], 0)
