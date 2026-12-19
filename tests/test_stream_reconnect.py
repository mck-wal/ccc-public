import unittest
from tests import test_engine as base
from ccc.rpc import RpcError


class Reconnect(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_dead_stream_does_not_wait_for_long_health_timer(self):
        jid=self.add()
        self.e.step()
        self.r._failure="fixture closed"
        self.e.step()
        self.assertIsNone(self.e.client)
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertEqual(self.db.diagnostics["monitor_retry"],self.clock+5)
        self.r._failure=None
        self.r.turn="t2"
        self.r.status="running"
        self.clock+=5
        self.e.step()
        self.assertEqual(self.db.diagnostics["monitor_retry"],0)
        self.assertIn("恢复",self.db.timeline(jid)[0]["note"])
        self.assertEqual(len(self.r.sent),1)

    def test_quota_still_checked_during_monitor_outage(self):
        self.add()
        self.e.step()
        def unavailable(*_):
            raise RpcError("private")
        self.r.inspect_thread=unavailable
        self.clock+=16
        self.e.step()
        self.r.state="blocked"
        self.clock+=1
        self.e.wake(True)
        self.e.step()
        self.assertEqual(self.db.get("quota")["state"],"blocked")
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertNotIn("private",repr(self.db.events()))
        self.assertEqual(len(self.r.sent),1)

    def test_account_flip_clears_previous_metadata(self):
        self.db.publish_context([dict(title="private")])
        self.db.activity["private"]={}
        self.r.acct="switched"
        with self.assertRaises(PermissionError):
            self.e.step()
        self.assertFalse(self.db.activity or self.db.context_rows())
        self.assertIsNone(self.e.owner)
        self.assertFalse(self.e.snap)
