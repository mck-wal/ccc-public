import threading
import unittest
from tests import test_engine as base
from tests.test_quota import FakeRpc,usage_reply
from ccc import quota


class ShutdownRace(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown

    def test_shutdown_during_trigger_before_reservation(self):
        self.r.state="idle"
        stopped=[]
        def trigger(rpc,before_send):
            stopped.append(self.e.request_shutdown())
            before_send()
            self.r.anchors+=1
        self.r.trigger=trigger
        self.e.schedule(self.r)
        self.assertEqual(stopped,[True])
        self.assertFalse(self.db.get("last_anchor"))
        self.assertEqual(self.r.anchors,0)

    def test_reservation_holds_until_flight_ends(self):
        self.r.state="idle"
        reserved=threading.Event()
        finish=threading.Event()
        def trigger(rpc,before_send):
            before_send()
            reserved.set()
            finish.wait(3)
            raise TimeoutError
        self.r.trigger=trigger
        worker=threading.Thread(target=self.e.schedule,args=(self.r,))
        worker.start()
        try:
            self.assertTrue(reserved.wait(2))
            self.assertFalse(self.e.request_shutdown())
            self.assertFalse(self.e.stop.is_set())
        finally:
            finish.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertTrue(self.db.get("last_anchor"))
        self.assertTrue(self.e.request_shutdown())

    def test_shutdown_between_quota_samples(self):
        rpc=FakeRpc(usage_replies=[usage_reply()])
        self.e.limits=quota
        self.db.set(account="")
        self.e.stop.set()
        q=self.e.probe(rpc)
        self.assertEqual(q["state"],"unknown")
        self.assertEqual(len(rpc.calls),2)
