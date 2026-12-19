import unittest
from unittest.mock import Mock

from tests import test_engine as base


class Recovery(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def test_skip_models_and_threads(self):
        self.db.set(skip_models=["gpt-6.2-sol"], skip_threads=["blocked-thread"])

        self.add("allowed-thread")
        row=self.db.jobs()[0]
        self.assertFalse(self.e.eligible(row))
        self.assertFalse(self.e.eligible(dict(row,model="other-model",thread_id="blocked-thread")))
        self.assertTrue(self.e.eligible(dict(row,model="other-model")))
        self.assertTrue(self.e.eligible(dict(row,kind="new")))

    def test_network_retry_round_trip(self):
        self.db.set(network=True)
        self.add()
        self.e.step()
        self.e.finish(self.db.jobs()[0],"network","t2")
        row=self.db.jobs()[0]
        self.assertEqual(row["due"],self.clock+60)
        self.clock+=61
        self.assertTrue(self.e.eligible(row))
        self.db.set(network=False)
        self.assertFalse(self.e.eligible(row))

    def test_errors(self):
        from ccc.sessions import _turn_status
        for code,kind in [("contextWindowExceeded","context"),("unauthorized","auth"),
                          ({"httpConnectionFailed":{}},"network"),("internalServerError","network"),
                          ("projectSpendLimitExceeded","budget"),("other","failed")]:
            self.assertEqual(_turn_status(dict(status="failed",error={"codexErrorInfo":code})),kind)
        self.assertEqual(_turn_status(dict(status="interrupted",error={"codexErrorInfo":"serverOverloaded"})),"stopped")

    def test_network_failure_uses_exponential_backoff(self):
        self.db.set(network=True)
        self.db.change = Mock()
        self.db.log = Mock()
        job_id = self.add("thread", "continue")
        running_job = {
            "id": job_id,
            "attempts": 2,
            "turn_id": "old",
            "thread_id": "thread",
            "prompt": "continue",
            "kind": "resume",
        }

        self.e.finish(running_job, "network", "old")

        args, kwargs = self.db.change.call_args
        self.assertEqual(args, (job_id, "running"))
        self.assertEqual(kwargs["state"], "wait")
        self.assertEqual(kwargs["kind"], "resume")
        self.assertEqual(kwargs["source"], "thread/old")
        self.assertEqual(kwargs["prompt"], "continue")
        self.assertEqual(kwargs["network"], 1)
        self.assertEqual(kwargs["attempts"], 3)
        self.assertEqual(kwargs["due"], self.clock + 240)

    def test_stopped_job_is_not_retried(self):
        self.db.change = Mock()
        self.db.log = Mock()
        job_id = self.add("thread")
        running_job = {
            "id": job_id,
            "attempts": 1,
            "turn_id": "old",
            "thread_id": "thread",
            "prompt": "",
            "kind": "new",
        }

        self.e.finish(running_job, "stopped", "old")

        args, kwargs = self.db.change.call_args
        self.assertEqual(args, (job_id, "running"))
        self.assertEqual(kwargs["state"], "stop")
        self.assertNotIn("kind", kwargs)
        self.assertNotIn("due", kwargs)
        self.assertNotIn("attempts", kwargs)
