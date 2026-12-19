import unittest
from ccc.rpc import Rpc
from tests import test_engine as base

class NoticeBuffer(unittest.TestCase):
    def test_deltas_and_repeated_rate_updates_do_not_fill_queue(self):
        client=Rpc().for_scheduler()
        for n in range(2000):
            client._notice(dict(method="item/agentMessage/delta",params={"delta":"private"*20}))
            client._notice(dict(method="account/rateLimits/updated",params={"owner":"private"}))
        self.assertEqual(client._events.qsize(),0)
        self.assertEqual(client.next_event(0),dict(method="account/rateLimits/updated",params={}))
        self.assertIsNone(client.next_event(0))

    def test_full_queue_forces_reconciliation_and_keeps_newest(self):
        client=Rpc().for_scheduler()
        for n in range(200):
            client._notice(dict(method="turn/completed",params={"threadId":"t",
                   "turn":dict(id=str(n),status="completed",items=["private"])}))
        self.assertEqual(client._events.qsize(),64)
        self.assertEqual(client.next_event(0)["method"],"ccc/recheck")
        remaining=[client.next_event(0) for _ in range(64)]
        self.assertEqual(remaining[-1]["params"]["turn"]["id"],"199")
        self.assertNotIn("private",repr(remaining))
        self.assertIsNone(client.next_event(0))

    def test_default_mode_unmodified(self):
        client=Rpc()
        event={"method":"other","params":{"ok":True}}
        client._notice(event)
        self.assertEqual(client.next_event(0),event)


class ForcedCheck(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add
    def test_recheck_never_resubmits(self):
        self.add()
        self.e.step()
        q=iter([dict(method="ccc/recheck"),None])
        self.r.next_event=lambda timeout:next(q)
        self.r.turn="t2"
        self.r.status="completed"
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(self.db.jobs()[0]["state"],"done")
