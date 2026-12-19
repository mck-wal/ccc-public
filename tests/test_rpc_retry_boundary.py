"""Exercise the production adapter; only the local server responses are fixtures."""
import unittest
from unittest.mock import patch
from ccc.rpc import TransportError, RpcError
from tests import test_recovery_pipeline as pipeline


class AdapterBoundary(unittest.TestCase):
    setUp=pipeline.Pipeline.setUp
    tearDown=pipeline.Pipeline.tearDown
    launch=pipeline.Pipeline.launch
    restart_before_reset=pipeline.Pipeline.restart_before_reset

    def disconnect_at(self,stage,exception):
        original=self.r.call
        def failing(method,params=None,timeout=30):
            if method==stage:
                raise exception
            return original(method,params,timeout)
        with patch.object(self.r,'call',side_effect=failing):
            self.e.step()
        return self.db.jobs()[0]

    def test_recovery_before_first_turn_request(self):
        self.restart_before_reset()
        row=self.disconnect_at("thread/resume",TransportError("private sample"))
        self.assertEqual((row["state"],row["attempts"],row["due"]),("wait",1,self.clock+40))
        self.assertFalse(self.r.sent)
        self.assertFalse(self.db.receipt_status(row["id"]))
        self.assertNotIn("private",repr(self.db.events()))
        self.db.set(template="custom text")
        self.clock+=41
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(self.r.sent[0]["input"][0]["text"],"custom text")
        self.assertEqual(self.db.jobs()[0]["state"],"running")

    def test_protocol_rejection_requires_review(self):
        self.restart_before_reset()
        row=self.disconnect_at("thread/resume",RpcError("private rejection"))
        self.assertEqual(row["state"],"check")
        self.assertFalse(self.r.sent)

    def test_started_turn_may_have_arrived(self):
        self.restart_before_reset()
        row=self.disconnect_at("turn/start",TransportError("lost response"))
        self.assertEqual(row["state"],"check")
        self.assertTrue(self.db.receipt_status(row["id"]))
        self.assertEqual(row["attempts"],0)

    def test_maximum_stops_repeated_disconnects(self):
        self.restart_before_reset()
        self.db.set(retry_limit=1)
        row=self.disconnect_at("thread/resume",TransportError("first"))
        self.clock+=41
        row=self.disconnect_at("thread/resume",TransportError("second"))
        self.assertEqual((row["state"],row["attempts"]),("pause",2))
        self.assertFalse(self.r.sent)

    def test_retry_never_ignores_changed_permission(self):
        self.restart_before_reset()
        self.disconnect_at("thread/resume",TransportError("private sample"))
        self.r.permission="on-request"
        self.clock+=41
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertFalse(self.r.sent)

