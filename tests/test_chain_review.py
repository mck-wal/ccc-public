import os
import tempfile
import unittest
from tests import test_engine as base
from tests.test_chain import legacy_jobs


class ChainReview(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def steps(self):
        self.db.set(catalog={"gpt-6-luna": ["low"], "gpt-6.2-sol": ["high"]})
        return [
            dict(title=t, prompt=t, model=m, effort=e, cwd=self.tmp.name,
                 priority=1, due=0, group="Demo")
            for m, e, t in [("gpt-6-luna", "low", "one"),
                            ("gpt-6.2-sol", "high", "two")]
        ]

    def test_review_requires_completion_and_approval(self):
        parent, child = legacy_jobs(self.db, self.steps(), review=True)
        self.assertFalse(self.db.approve_step(child, parent))
        self.db.change(parent, "wait", state="running")
        self.db.change(parent, "running", state="done")
        child_job = next(j for j in self.db.jobs() if j["id"] == child)
        self.assertIn("确认", self.db.hold_reason(child_job))
        self.assertTrue(self.db.approve_step(child, parent))
        child_job = next(j for j in self.db.jobs() if j["id"] == child)
        self.assertFalse(self.db.hold_reason(child_job))
        self.assertFalse(self.db.approve_step(child, parent))

    def test_another_store_cannot_approve(self):
        parent, child = legacy_jobs(self.db, self.steps(), review=True)
        with tempfile.TemporaryDirectory() as directory:
            foreign = type(self.db)(os.path.join(directory, "other.sqlite3"))
            try:
                self.assertFalse(foreign.approve_step(child, parent))
            finally:
                foreign.db.close()

    def test_review_defaults_to_false(self):
        parent, child = legacy_jobs(self.db, self.steps())
        self.db.change(parent, "wait", state="running")
        self.db.change(parent, "running", state="done")
        child_job = next(j for j in self.db.jobs() if j["id"] == child)
        self.assertFalse(self.db.hold_reason(child_job))


if __name__ == "__main__":
    unittest.main()