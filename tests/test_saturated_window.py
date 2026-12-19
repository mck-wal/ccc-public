import unittest
from tests import test_window_follow as base


class SaturatedWindow(unittest.TestCase):
    setUp = base.WindowFollow.setUp
    tearDown = base.WindowFollow.tearDown
    sample = base.WindowFollow.sample

    def test_five_hour_saturation_rearms_once_after_idle(self):
        self.db.set(last_anchor={"account": "a", "at": self.clock - 600})
        self.sample("blocked", 100, self.clock + 17000)
        self.e.schedule(self.r)
        self.clock += 120
        self.sample("idle", 0, self.clock + 18000)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors, 0)
        self.clock += 16881
        self.sample("idle", 0, self.clock + 18000)
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors, 1)

    def test_weekly_block_does_not_open_five_hour_window(self):
        initial_anchor = self.clock - 600
        self.db.set(last_anchor={"account": "a", "at": initial_anchor})
        self.sample("blocked", 0, self.clock + 17000, weekly=100)
        self.e.schedule(self.r)
        self.clock += 120
        self.sample("idle", 0, self.clock + 18000, weekly=0)
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors, 0)
        self.assertEqual(self.db.get("last_anchor")["at"], initial_anchor)
