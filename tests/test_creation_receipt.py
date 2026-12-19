import unittest
from unittest.mock import Mock

from ccc.sessions import create
from tests.test_sessions import CWD, EFFORT, MODEL, THREAD_ID, FakeRpc, started_thread


class CreationReceiptTests(unittest.TestCase):
    def test_settings_failure_keeps_receipt_before_settings_update(self):
        rpc = FakeRpc(**{
            "thread/start": [started_thread()],
            "thread/settings/update": [RuntimeError("settings failed")],
        })
        events = []
        call = rpc.call

        def tracked_call(method, params=None, timeout=30):
            events.append(method)
            return call(method, params, timeout)

        rpc.call = tracked_call
        rpc.on_created = Mock(side_effect=lambda thread_id: events.append("created"))
        with self.assertRaisesRegex(RuntimeError, "settings failed"):
            create(rpc, title='demo', cwd=CWD, model=MODEL, effort=EFFORT)
        rpc.on_created.assert_called_once_with(THREAD_ID)
        self.assertLess(events.index("created"), events.index("thread/settings/update"))

    def test_model_mismatch_does_not_record_receipt(self):
        rpc = FakeRpc(**{"thread/start": [started_thread(model="other-model")]})
        rpc.on_created = Mock()
        with self.assertRaises(ValueError):
            create(rpc, title='demo', cwd=CWD, model=MODEL, effort=EFFORT)
        rpc.on_created.assert_not_called()

    def test_receipt_failure_stops_before_settings_and_turn_start(self):
        rpc = FakeRpc(**{"thread/start": [started_thread()]})
        rpc.on_created = Mock(side_effect=RuntimeError("receipt failed"))
        with self.assertRaisesRegex(RuntimeError, "receipt failed"):
            create(rpc, title='demo', cwd=CWD, model=MODEL, effort=EFFORT)
        self.assertEqual([method for method, _ in rpc.calls], ["thread/start"])
