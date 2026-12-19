import unittest

from tests import test_engine as base


class DeadlineTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def add_job(self, *, due, deadline=0, **kwargs):
        self.db.set(timer=False)
        return self.db.add(
            "test",
            "do",
            self.tmp.name,
            "gpt-6.2-sol",
            "high",
            due=due,
            deadline=deadline,
            **kwargs,
        )

    def status(self, jid):
        return next(row["state"] for row in self.db.jobs() if row["id"]==jid)

    def test_nonzero_deadline_must_be_after_due(self):
        due = self.clock + 20
        for deadline in (due, due - 1):
            with self.subTest(deadline=deadline):
                with self.assertRaises(ValueError):
                    self.add_job(due=due, deadline=deadline)

    def test_deadline_cannot_be_combined_with_daily_period(self):
        with self.assertRaises(ValueError):
            self.add_job(
                due=self.clock + 10,
                deadline=self.clock + 20,
                pattern="daily",
            )

    def test_expired_job_pauses_without_sending_and_can_resume(self):
        due = self.clock + 5
        deadline = self.clock + 10
        jid = self.add_job(due=due, deadline=deadline)

        self.clock = deadline
        self.e.step()

        self.assertEqual(self.status(jid), "pause")
        self.assertEqual(self.r.sent, [])

        self.db.edit(jid, deadline=self.clock + 60)
        self.db.action(jid, "wait")
        self.e.step()

        self.assertEqual(self.status(jid), "running")
        self.assertEqual(len(self.r.sent), 1)

    def test_running_job_is_not_paused_when_deadline_passes(self):
        deadline = self.clock + 10
        jid = self.add_job(due=self.clock, deadline=deadline)

        self.e.step()
        self.assertEqual(self.status(jid), "running")
        self.assertEqual(len(self.r.sent), 1)

        self.clock = deadline
        self.e.step()

        self.assertEqual(self.status(jid), "running")
        self.assertEqual(len(self.r.sent), 1)
