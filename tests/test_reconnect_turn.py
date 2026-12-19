import unittest
from tests import test_engine as base


class ReconnectTurn(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_stopped_but_turn_still_open_remains_running(self):
        self.add()
        self.e.step()
        self.r.status="stopped"
        self.r.turn="t2"
        self.e.turn_still_open=lambda job:True
        self.clock+=16
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertEqual(len(self.r.sent),1)
        self.r.status="completed"
        self.clock+=46
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"done")
        self.assertEqual(len(self.r.sent),1)

    def test_stopped_and_turn_closed_stops_normally(self):
        self.add()
        self.e.step()
        self.r.status="stopped"
        self.r.turn="t2"
        self.e.turn_still_open=lambda job:False
        self.clock+=16
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
        self.assertEqual(len(self.r.sent),1)

    def test_different_new_turn_does_not_restore_old_turn(self):
        self.add()
        self.e.step()
        self.r.status="stopped"
        self.r.turn="t3"
        self.e.turn_still_open=lambda job:True
        self.clock+=16
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
        self.assertEqual(len(self.r.sent),1)
