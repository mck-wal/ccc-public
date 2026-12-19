"""Regression tests for precise active-writer RPC error recognition."""

import unittest

from ccc import rpc


THREAD_ID = "12345678-1234-5678-9abc-1234567890ab"
OTHER_THREAD_ID = "87654321-4321-8765-cba9-ba0987654321"
REASON = f"thread {THREAD_ID} already has an active writer"
LEGACY_REASON = f"thread-store conflict: {REASON}"
_MISSING = object()


class _ResponseRpc(rpc.Rpc):
    def __init__(self, response):
        super().__init__()
        self._started = True
        self.response = response
        self.requests = []

    def _send(self, request):
        self.requests.append(request)
        self._deliver_response({"id": request["id"], **self.response})


class _UnexpectedRpc(rpc.Rpc):
    def __init__(self):
        super().__init__()
        self._started = True

    def _send(self, request):
        raise LookupError("unexpected adapter failure")


class ActiveWriterRpcTests(unittest.TestCase):
    def _call(self, message, method="thread/resume", params=None, error=_MISSING):
        if error is _MISSING:
            error = {"code": -32600, "message": message}
        client = _ResponseRpc({"error": error})
        if params is None:
            params = {"threadId": THREAD_ID}
        return client.call(method, params)

    def _assert_active_writer(self, message):
        with self.assertRaises(rpc.ActiveWriterError):
            self._call(message)

    def _assert_generic_rpc_error(self, message, **kwargs):
        with self.assertRaises(rpc.RpcError) as raised:
            self._call(message, **kwargs)
        self.assertIs(type(raised.exception), rpc.RpcError)

    def test_matches_unprefixed_fixed_reason(self):
        self._assert_active_writer(REASON)

    def test_real_rpc_call_maps_official_error_message(self):
        client = _ResponseRpc({"error": {"code": -32600, "message": REASON}})
        with self.assertRaises(rpc.ActiveWriterError):
            client.call("thread/resume", {"threadId": THREAD_ID})
        self.assertEqual(
            client.requests,
            [{"id": 1, "method": "thread/resume", "params": {"threadId": THREAD_ID}}],
        )

    def test_matches_nested_resume_and_session_wrappers(self):
        message = f"failed to resume thread: failed to create session: {LEGACY_REASON}"
        self._assert_active_writer(message)
        self._assert_active_writer(f"thread persistence: {LEGACY_REASON}")

    def test_prefix_length_does_not_affect_matching(self):
        message = f"app-server wrapper {('detail ' * 30)}: {REASON}"
        self._assert_active_writer(message)

    def test_rejects_a_different_thread_id(self):
        message = f"thread {OTHER_THREAD_ID} already has an active writer"
        self._assert_generic_rpc_error(message)

    def test_rejects_when_requested_thread_does_not_match_error_thread(self):
        with self.assertRaises(rpc.RpcError) as raised:
            self._call(REASON, params={"threadId": OTHER_THREAD_ID})
        self.assertIs(type(raised.exception), rpc.RpcError)

    def test_rejects_other_methods(self):
        self._assert_generic_rpc_error(REASON, method="thread/start")

    def test_rejects_missing_or_malformed_thread_parameters(self):
        self._assert_generic_rpc_error(REASON, params=["threadId", THREAD_ID])

    def test_rejects_other_errors(self):
        self._assert_generic_rpc_error("thread-store conflict: thread is busy")
        self._assert_generic_rpc_error(
            REASON,
            error={"code": -32000, "message": REASON},
        )

    def test_rejects_negated_reasons(self):
        self._assert_generic_rpc_error(f"not {REASON}")
        self._assert_generic_rpc_error(f"not: {REASON}")
        self._assert_generic_rpc_error(f"failed to resume thread: no {REASON}")

    def test_rejects_trailing_garbage(self):
        self._assert_generic_rpc_error(f"{REASON} (retry later)")

    def test_unrecognized_error_shapes_remain_generic(self):
        for error in ("opaque server error", None, {"code": -32000, "message": [REASON]}):
            with self.subTest(error=error):
                self._assert_generic_rpc_error(None, error=error)

    def test_unexpected_adapter_exception_is_preserved(self):
        client = _UnexpectedRpc()
        with self.assertRaisesRegex(LookupError, "unexpected adapter failure"):
            client.call("thread/resume", {"threadId": THREAD_ID})


if __name__ == "__main__":
    unittest.main()
