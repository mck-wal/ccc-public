import unittest
from unittest.mock import Mock
from tests import test_engine as base


class TimedPause(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_refreshes_before_sending_after_expiry(self):
        self.db.set(timer=False)
        self.add()
        self.e.next_read=self.clock+900
        self.e.snap={"state":"blocked"}
        self.db.pause_until(self.clock+8)
        self.assertEqual(self.e.step(),8)
        self.r.state="blocked"
        self.clock+=8
        self.e.step()
        self.assertFalse(self.db.get("paused"))
        self.assertEqual(self.db.get("last_probe"),self.clock)
        self.assertFalse(self.r.sent)

    def test_extend_and_manual_override(self):
        self.db.pause_until(self.clock+10)
        self.db.pause_until(self.clock+100)
        self.assertFalse(self.db.resume_if_due(self.clock+30))
        self.assertTrue(self.db.get("paused"))
        self.db.set(paused=True)
        self.assertFalse(self.db.resume_if_due(self.clock+300))
        self.assertTrue(self.db.get("paused"))

    def test_existing_run_monitored_during_pause(self):
        self.add()
        self.e.step()
        self.db.pause_until(self.clock+1000)
        self.r.status="completed"
        self.r.turn="t2"
        self.clock+=50
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"done")
        self.assertTrue(self.db.get("paused"))
