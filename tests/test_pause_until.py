import unittest

from ccc.store import Store
from tests import test_engine as base


class PauseUntilTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def test_pause_until_blocks_then_resumes(self):
        self.add()
        until = self.clock + 10
        self.db.pause_until(until)
        self.assertTrue(self.db.get("paused"))
        self.assertEqual(self.db.get("pause_until"), until)
        self.e.step()
        self.assertEqual(self.r.sent, [])
        self.clock = until
        self.e.step()
        self.assertEqual(self.r.sent, [("new", "do")])

    def test_manual_pause_cancels_deadline(self):
        self.add()
        until = self.clock + 10
        self.db.pause_until(until)
        self.db.set(paused=True)
        self.clock = until + 1
        self.e.step()
        self.assertTrue(self.db.get("paused"))
        self.assertEqual(self.db.get("pause_until"),0)
        self.assertEqual(self.r.sent, [])

    def test_manual_resume_clears_deadline(self):
        self.add()
        self.db.pause_until(self.clock + 10)
        self.db.set(paused=False)
        self.assertFalse(self.db.get("paused"))
        self.assertEqual(self.db.get("pause_until"),0)
        self.e.step()
        self.assertEqual(self.r.sent, [("new", "do")])

    def test_pause_until_survives_reopen(self):
        until = self.clock + 10
        self.db.pause_until(until)
        self.db.close()
        self.db = Store(self.path)
        self.assertTrue(self.db.get("paused"))
        self.assertEqual(self.db.get("pause_until"), until)
