import unittest
from tests import test_engine as base


class MissingTurn(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def prepare(self):
        jid=self.add()
        self.e.step()
        self.r.turn=None
        self.r.status="empty"
        self.clock+=16
        return jid

    def test_recover_without_resending(self):
        jid=self.prepare()
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertIn("复核",self.db.timeline(jid)[0]["note"])
        self.r.turn="t2"
        self.r.status="running"
        self.clock+=16
        self.e.step()
        self.assertIn("重新确认",self.db.timeline(jid)[0]["note"])
        self.r.status="completed"
        self.clock+=46
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"done")
        self.assertEqual(len(self.r.sent),1)

    def test_unknown_does_not_falsely_close_task(self):
        jid=self.prepare()
        for i in range(3):
            self.e.step()
            self.clock+=16
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(self.db.timeline(jid)[0]["state"],"需核对")

    def test_other_turn_still_protects_user_changes(self):
        self.prepare()
        self.r.status="running"
        self.r.turn="different"
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
        self.assertEqual(len(self.r.sent),1)
