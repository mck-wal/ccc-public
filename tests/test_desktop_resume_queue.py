"""Separate-writer resume: verify admission, one native delivery and receipt boundaries.

All RPC calls below terminate in the fixture. No Codex process or live queue is used.
"""
import unittest
from copy import deepcopy

from ccc import sessions
from tests.test_sessions import CWD, EFFORT, MODEL, thread_read, turn

TID = "79769a81-b822-4865-ac80-68eca41681ce"
PREVIOUS = "0da1c0b4-ba3f-41d7-829f-f7ddeea031b2"
NONCE = "b6d5e441-afaf-45a7-a5bc-1f76d509b129"
QID = "fbf896a4-a0ce-4e96-9a09-a5fa391233c6"
PROMPT = "继续。\n按原有要求。"


class QueueRpc:
    def __init__(self):
        self.calls = []
        self.events = []
        self.list_reply = {"data": [], "nextCursor": None}
        self.thread_reply = thread_read(thread_id=TID)
        self.latest = turn(PREVIOUS, status="failed", error={"codexErrorInfo": "usageLimitExceeded"})
        self.reply = {"queuedSubmission": {
            "id": QID, "clientUserMessageId": NONCE,
            "input": [{"type": "text", "text": PROMPT}],
        }}
        self.block_admission = False
        self.latest_after_list = None

    def before_turn(self):
        self.events.append("reserve")
        if self.block_admission:
            raise PermissionError("job cancelled just before dispatch")
        return NONCE

    def call(self, method, params=None, **_options):
        self.calls.append((method, deepcopy(params)))
        self.events.append(method)
        if method == "thread/read":
            return deepcopy(self.thread_reply)
        if method == "thread/turns/list":
            return {"data": [deepcopy(self.latest)], "nextCursor": None}
        if method == "thread/queue/list":
            if self.latest_after_list is not None:
                self.latest = self.latest_after_list
            if isinstance(self.list_reply, Exception):
                raise self.list_reply
            return deepcopy(self.list_reply)
        if method == "thread/queue/add":
            if isinstance(self.reply, Exception):
                raise self.reply
            return deepcopy(self.reply)
        raise AssertionError(f"unexpected method {method}")


class DesktopResumeQueueTests(unittest.TestCase):
    def run_enqueue(self, rpc):
        return sessions.enqueue_resume(rpc, TID, PREVIOUS, PROMPT, MODEL, EFFORT, CWD)

    def assert_no_admission(self, rpc):
        self.assertNotIn("reserve", rpc.events)
        self.assertNotIn("thread/queue/add", rpc.events)
        self.assertNotIn("turn/start", rpc.events)
        self.assertNotIn("thread/queue/start", rpc.events)

    def test_original_thread_receives_exact_nonce_and_text_without_second_writer(self):
        rpc = QueueRpc()
        result = self.run_enqueue(rpc)
        adds = [p for name, p in rpc.calls if name == "thread/queue/add"]
        self.assertEqual(len(adds), 1)
        self.assertEqual(adds[0]["threadId"], TID)
        self.assertEqual(adds[0]["clientUserMessageId"], NONCE)
        self.assertEqual([(v["type"], v["text"]) for v in adds[0]["input"]], [("text", PROMPT)])
        self.assertNotIn("sandbox", adds[0])
        self.assertNotIn("approvalPolicy", adds[0])
        self.assertNotIn("model", adds[0])
        self.assertEqual(rpc.events.count("reserve"), 1)
        self.assertLess(rpc.events.index("thread/queue/list"), rpc.events.index("reserve"))
        self.assertLess(rpc.events.index("reserve"), rpc.events.index("thread/queue/add"))
        self.assertFalse(set(rpc.events) & {"thread/start", "thread/resume", "turn/start", "turn/steer"})
        self.assertEqual(result, QID)  # Admission is not proof of a new model turn.

    def test_existing_user_queue_or_incomplete_read_prevents_admission(self):
        for page in ({"data": [{"id":"manual","clientUserMessageId":"other","input":[]}]},
                     {"data": [], "nextCursor": "more"}, {"data": None}, {}, [], TimeoutError("list failed")):
            with self.subTest(page=page):
                rpc = QueueRpc()
                rpc.list_reply = page
                with self.assertRaises(sessions.ResumeQueueUnavailable):
                    self.run_enqueue(rpc)
                self.assert_no_admission(rpc)

    def test_replacement_turn_or_changed_status_config_identity_prevents_admission(self):
        for kind in ("new-turn", "completed", "interrupted", "model", "effort", "cwd", "wrong-thread"):
            with self.subTest(kind=kind):
                rpc = QueueRpc()
                if kind == "new-turn":
                    rpc.latest["id"] = "replacement"
                elif kind == "completed":
                    rpc.latest.update(status="completed", error=None)
                elif kind == "interrupted":
                    rpc.latest["status"] = "interrupted"
                else:
                    key = {"model":"model", "effort":"reasoningEffort",
                           "cwd":"cwd", "wrong-thread":"id"}[kind]
                    rpc.thread_reply["thread"][key] = "other"
                with self.assertRaises(Exception):
                    self.run_enqueue(rpc)
                self.assert_no_admission(rpc)

    def test_quota_interrupted_state_waits_for_writer_release_without_enqueuing(self):
        rpc=QueueRpc()
        rpc.latest["status"]="interrupted"
        with self.assertRaises(sessions.ResumeQueueUnavailable):
            self.run_enqueue(rpc)
        self.assert_no_admission(rpc)

    def test_turn_changed_while_checking_queue_is_not_admitted(self):
        rpc = QueueRpc()
        rpc.latest_after_list = turn("manual", status="completed")
        with self.assertRaises(ValueError):
            self.run_enqueue(rpc)
        self.assert_no_admission(rpc)
        self.assertEqual(rpc.events.count("thread/turns/list"), 2)

    def test_native_quota_and_durable_reservation_are_required(self):
        for condition in ("web", "network", "no-callback"):
            with self.subTest(condition=condition):
                rpc = QueueRpc()
                model = MODEL
                if condition == "web":
                    model = "chatgpt-web/gpt-6.2-sol"
                elif condition == "network":
                    rpc.network_turn = PREVIOUS
                else:
                    rpc.before_turn = None
                with self.assertRaises(sessions.ResumeQueueUnavailable):
                    sessions.enqueue_resume(rpc, TID, PREVIOUS, PROMPT, model, EFFORT, CWD)
                self.assert_no_admission(rpc)
                self.assertEqual(rpc.calls, [])

    def test_official_default_empty_text_elements_in_readback(self):
        rpc = QueueRpc()
        rpc.reply["queuedSubmission"]["input"][0]["text_elements"] = []
        self.assertEqual(self.run_enqueue(rpc), QID)

    def test_fresh_cancellation_before_write_never_adds(self):
        rpc = QueueRpc()
        rpc.block_admission = True
        with self.assertRaises(PermissionError):
            self.run_enqueue(rpc)
        self.assertEqual(rpc.events.count("reserve"), 1)
        self.assertNotIn("thread/queue/add", rpc.events)

    def test_ambiguous_reply_never_triggers_another_add_or_turn_start(self):
        for failure in ("timeout", "wrong-nonce", "wrong-text", "missing-id", "extra-input", "styled-input"):
            with self.subTest(failure=failure):
                rpc = QueueRpc()
                ack = rpc.reply["queuedSubmission"]
                if failure == "timeout":
                    rpc.reply = TimeoutError("response not received")
                elif failure == "wrong-nonce":
                    ack["clientUserMessageId"] = "other"
                elif failure == "wrong-text":
                    ack["input"][0]["text"] = "something else"
                elif failure == "missing-id":
                    del ack["id"]
                elif failure == "styled-input":
                    ack["input"][0]["text_elements"] = [{"byteRange": {"start": 0, "end": 3}}]
                else:
                    ack["input"].append({"type":"text", "text":"extra"})
                with self.assertRaises(Exception):
                    self.run_enqueue(rpc)
                self.assertEqual(rpc.events.count("reserve"), 1)
                self.assertEqual(rpc.events.count("thread/queue/add"), 1)
                self.assertNotIn("turn/start", rpc.events)
                self.assertNotIn("thread/queue/start", rpc.events)


if __name__ == "__main__":
    unittest.main()
