import unittest
from threading import Event
from unittest.mock import patch
from tests import test_engine as base
from ccc import quota


class ReadRecovery(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_retry_once_after_inconclusive_probe_then_dispatch_only_once(self):
        self.add("original")
        reads=[]
        original=self.r.read
        def read(rpc,pool):
            if not reads:
                reads.append("incomplete")
                return {"account":None,"state":"unknown","pool":pool}
            return original(rpc,pool)
        self.r.read=read
        submitted=Event()
        original_resume=self.r.resume
        def dispatched(*args):
            result=original_resume(*args)
            submitted.set()
            return result
        self.r.resume=dispatched
        delays=[]
        def wake(delay):
            delays.append(delay)
            if len(delays)==1:
                self.assertFalse(self.r.sent)
                self.assertEqual(self.db.get("quota")["state"],"unknown")
                self.assertIsNone(self.e.owner)
                self.clock+=delay
            else:
                # The new independent lane sends asynchronously. Observe its
                # actual result before simulating a shutdown.
                self.assertTrue(submitted.wait(2))
                self.e.stop.set()
        with patch.object(self.e.woken,"wait",side_effect=wake):
            self.e.run()
        self.assertEqual(delays[0],5)
        self.assertEqual(self.r.sent,[("original",base.DEFAULT)])
        self.assertEqual(self.e.retry,0)
        self.assertEqual(self.db.jobs()[0]["state"],"running")

    def test_limit_read_error_sanitized(self):
        self.add()
        self.e.limits=quota
        def offline(method,*args):
            if method=="account/read":
                return {"account":{"email":"private@example.invalid"}}
            raise OSError("private: sensitive server response")
        self.r.call=offline
        with patch.object(self.e.woken,"wait",side_effect=lambda delay:self.e.stop.set()):
            self.e.run()
        self.assertNotIn("private",repr(self.db.events()))
        self.assertIn("额度读取失败",repr(self.db.events()))
        self.assertEqual(self.db.get("quota")["state"],"unknown")
        self.assertFalse(self.r.sent or self.r.anchors)

    def test_mismatched_account_does_not_enter_fast_retry(self):
        self.add("existing")
        self.r.acct="other"
        delays=[]
        def wake(delay):
            delays.append(delay)
            self.e.stop.set()
        with patch.object(self.e.woken,"wait",side_effect=wake):
            self.e.run()
        self.assertEqual(delays,[30])
        self.assertFalse(self.r.sent or self.r.anchors)
        self.assertEqual(self.db.jobs()[0]["state"],"wait")

