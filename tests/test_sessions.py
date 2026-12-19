import unittest

from ccc.sessions import create, inspect_thread, resume, send_new


THREAD_ID = "thread-123"
TURN_ID = "turn-old"
NEW_TURN_ID = "turn-new"
CWD = r"C:\workspace\CCC"
MODEL = "gpt-6.2"
EFFORT = "high"


def thread_read(*, model=MODEL, effort=EFFORT, cwd=CWD, thread_id=THREAD_ID):
    return {
        "thread": {
            "id": thread_id,
            "cwd": cwd,
            "model": model,
            "reasoningEffort": effort,
            "status": {"type": "idle"},
            "turns": [],
        }
    }


def turns_page(*turns):
    return {"data": list(turns)}


def turn(turn_id=TURN_ID, status="interrupted", error=None):
    return {"id": turn_id, "status": status, "error": error, "items": []}


def resumed(*, sandbox_type="dangerFullAccess", model=MODEL, effort=EFFORT,
            cwd=CWD, include_profile=True, thread_id=THREAD_ID):
    result = {
        "thread": {"id": thread_id, "cwd": cwd, "model": model},
        "sandbox": {"type": sandbox_type},
        "approvalPolicy": "never",
        "approvalsReviewer": "user",
        "cwd": cwd,
        "model": model,
        "modelProvider": "openai",
        "reasoningEffort": effort,
    }
    if include_profile:
        result["activePermissionProfile"] = None
    return result


def started_thread(*, model=MODEL, cwd=CWD, thread_id=THREAD_ID):
    return {
        "thread": {"id": thread_id},
        "model": model,
        "modelProvider": "openai",
        "cwd": cwd,
        "sandbox": {"type": "workspaceWrite"},
        "approvalPolicy": "on-request",
        "approvalsReviewer": "user",
    }


class FakeRpc:
    def __init__(self, **responses):
        self.responses = {name: list(values) for name, values in responses.items()}
        self.calls = []

    def call(self, method, params=None, timeout=30):
        self.calls.append((method, params))
        values = self.responses.get(method)
        if not values:
            raise AssertionError(f"unexpected or exhausted RPC method {method}")
        result = values.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def add_inspection(rpc, page, *, model=MODEL, effort=EFFORT, cwd=CWD):
    rpc.responses.setdefault("thread/read", []).append(
        thread_read(model=model, effort=effort, cwd=cwd)
    )
    rpc.responses.setdefault("thread/turns/list", []).append(page)


def no_permission_overrides(params):
    return not any(key in params for key in (
        "permissions", "sandbox", "sandboxPolicy", "approvalPolicy", "approvalsReviewer"
    ))


class InspectThreadTests(unittest.TestCase):
    def test_empty_thread_returns_metadata_and_empty_status(self):
        rpc = FakeRpc(
            **{
                "thread/read": [thread_read()],
                "thread/turns/list": [turns_page()],
            }
        )
        result = inspect_thread(rpc, THREAD_ID)
        self.assertEqual(result, {
            "thread_id": THREAD_ID,
            "turn_id": None,
            "status": "empty",
            "cwd": CWD,
            "model": MODEL,
            "effort": EFFORT,
        })
        self.assertEqual(rpc.calls[0], ("thread/read", {"threadId": THREAD_ID, "includeTurns": False}))
        self.assertEqual(rpc.calls[1], (
            "thread/turns/list", {"threadId": THREAD_ID, "limit": 1, "sortDirection": "desc"}
        ))

    def test_uses_only_the_latest_turn(self):
        rpc = FakeRpc(
            **{
                "thread/read": [thread_read()],
                "thread/turns/list": [turns_page(turn("newest", "completed"), turn("older", "failed"))],
            }
        )
        result = inspect_thread(rpc, THREAD_ID)
        self.assertEqual((result["turn_id"], result["status"]), ("newest", "completed"))

    def test_status_mapping(self):
        cases = (
            (turn(status="inProgress"), "running"),
            (turn(status="completed"), "completed"),
            (turn(status="interrupted", error={"codexErrorInfo": "usageLimitExceeded"}), "quota"),
            (turn(status="failed", error={"codexErrorInfo": "sessionBudgetExceeded"}), "budget"),
            (turn(status="interrupted", error={"codexErrorInfo": "rateLimitExceeded"}), "stopped"),
            (turn(status="failed", error={"message": "usage limit exceeded"}), "failed"),
            (turn(status="futureStatus"), "unknown"),
        )
        for latest, expected in cases:
            with self.subTest(status=latest["status"], expected=expected):
                rpc = FakeRpc(
                    **{
                        "thread/read": [thread_read()],
                        "thread/turns/list": [turns_page(latest)],
                    }
                )
                self.assertEqual(inspect_thread(rpc, THREAD_ID)["status"], expected)

    def test_tagged_spend_limit_error_requires_budget_review(self):
        rpc = FakeRpc(
            **{
                "thread/read": [thread_read()],
                "thread/turns/list": [turns_page(turn(error={
                    "codexErrorInfo": {"apiKeySpendLimitExceeded": {}}
                }))],
            }
        )
        self.assertEqual(inspect_thread(rpc, THREAD_ID)["status"], "budget")

    def test_invalid_thread_reply_is_unknown(self):
        rpc = FakeRpc(**{"thread/read": [{"thread": {"id": "another-thread"}}]})
        self.assertEqual(inspect_thread(rpc, THREAD_ID)["status"], "unknown")
        self.assertEqual(len(rpc.calls), 1)


class ResumeTests(unittest.TestCase):
    def make_rpc(self, *, after=None, resumed_reply=None):
        rpc = FakeRpc(**{
            "thread/resume": [resumed_reply or resumed()],
            "turn/start": [{"turn": {"id": NEW_TURN_ID, "status": "inProgress"}}],
        })
        rpc.saved_permissions = ({"type": "disabled"}, "never")
        add_inspection(rpc, turns_page(turn(error={"codexErrorInfo": "usageLimitExceeded"})))
        add_inspection(rpc, after or turns_page(turn(error={"codexErrorInfo": "usageLimitExceeded"})))
        return rpc

    def test_resumes_quota_turn_and_preserves_full_access(self):
        rpc = self.make_rpc()
        result = resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertEqual(result, {"thread_id": THREAD_ID, "turn_id": NEW_TURN_ID})
        resume_call = next(call for call in rpc.calls if call[0] == "thread/resume")
        self.assertEqual(resume_call[1], {"threadId": THREAD_ID, "excludeTurns": True})
        start_call = next(call for call in rpc.calls if call[0] == "turn/start")
        self.assertEqual(start_call[1], {
            "threadId": THREAD_ID,
            "input": [{"type": "text", "text": "continue"}],
            "model": MODEL,
            "effort": EFFORT,
            "cwd": CWD,
        })
        self.assertTrue(no_permission_overrides(start_call[1]))

    def test_rejects_turn_id_mismatch_before_resume(self):
        rpc = FakeRpc(**{
            "thread/read": [thread_read()],
            "thread/turns/list": [turns_page(turn("newer", error={"codexErrorInfo": "usageLimitExceeded"}))],
        })
        with self.assertRaisesRegex(ValueError, "latest turn id changed"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("thread/resume", [method for method, _ in rpc.calls])

    def test_rejects_non_quota_interruption(self):
        rpc = FakeRpc(**{
            "thread/read": [thread_read()],
            "thread/turns/list": [turns_page(turn(error={"codexErrorInfo": "rateLimitExceeded"}))],
        })
        with self.assertRaisesRegex(ValueError, "not a confirmed quota"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("thread/resume", [method for method, _ in rpc.calls])

    def test_blocks_missing_original_permission_snapshot_without_write_rpc(self):
        rpc = self.make_rpc()
        del rpc.saved_permissions
        with self.assertRaisesRegex(PermissionError, "Permission state is incomplete"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("thread/resume", [method for method, _ in rpc.calls])
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_rejects_unknown_custom_profile_despite_matching_legacy_mode(self):
        response = resumed()
        response["activePermissionProfile"] = {"id": "mystery", "extends": None}
        rpc = self.make_rpc(resumed_reply=response)
        with self.assertRaisesRegex(PermissionError, "custom permission profile"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_rejects_missing_permission_profile_snapshot(self):
        rpc = self.make_rpc(resumed_reply=resumed(include_profile=False))
        with self.assertRaisesRegex(PermissionError, "active permission profile"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_rejects_model_mismatch(self):
        rpc = self.make_rpc(resumed_reply=resumed(model="gpt-other"))
        with self.assertRaisesRegex(ValueError, "different model"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_rechecks_latest_turn_after_loading(self):
        rpc = self.make_rpc(after=turns_page(turn("newer", "completed")))
        with self.assertRaisesRegex(ValueError, "changed while loading"):
            resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])


class CreateTests(unittest.TestCase):
    def test_creates_and_names_thread_without_starting_a_turn(self):
        rpc = FakeRpc(**{
            "thread/start": [started_thread()],
            "thread/settings/update": [{}],
            "thread/name/set": [{}],
            "thread/read": [thread_read()],
        })
        self.assertEqual(create(rpc, "CCC job", CWD, MODEL, EFFORT), THREAD_ID)
        self.assertEqual([method for method, _ in rpc.calls], [
            "thread/start", "thread/settings/update", "thread/name/set", "thread/read"
        ])
        start_params = rpc.calls[0][1]
        self.assertEqual(start_params, {
            "cwd": CWD,
            "model": MODEL,
            "ephemeral": False,
            "allowProviderModelFallback": False,
        })
        self.assertTrue(no_permission_overrides(start_params))
        self.assertEqual(rpc.calls[1][1], {"threadId": THREAD_ID, "effort": EFFORT})
        self.assertTrue(no_permission_overrides(rpc.calls[1][1]))
        self.assertEqual(rpc.calls[2][1], {"threadId": THREAD_ID, "name": "CCC job"})

    def test_rejects_provider_model_fallback(self):
        rpc = FakeRpc(**{"thread/start": [started_thread(model="gpt-fallback")]})
        with self.assertRaisesRegex(ValueError, "implicit model change"):
            create(rpc, "CCC job", CWD, MODEL, EFFORT)
        self.assertNotIn("thread/name/set", [method for method, _ in rpc.calls])


class SendNewTests(unittest.TestCase):
    def make_rpc(self, *, after=None, resumed_reply=None):
        rpc = FakeRpc(**{
            "thread/resume": [resumed_reply or resumed(sandbox_type="workspaceWrite")],
            "turn/start": [{"turn": {"id": NEW_TURN_ID, "status": "inProgress"}}],
        })
        add_inspection(rpc, turns_page())
        add_inspection(rpc, after or turns_page())
        return rpc

    def test_loads_empty_thread_and_starts_first_turn_with_default_permissions(self):
        rpc = self.make_rpc()
        result = send_new(rpc, THREAD_ID, "first prompt", MODEL, EFFORT, CWD)
        self.assertEqual(result, {"thread_id": THREAD_ID, "turn_id": NEW_TURN_ID})
        resume_call = next(call for call in rpc.calls if call[0] == "thread/resume")
        self.assertEqual(resume_call[1], {"threadId": THREAD_ID, "excludeTurns": True})
        start_call = next(call for call in rpc.calls if call[0] == "turn/start")
        self.assertEqual(start_call[1]["model"], MODEL)
        self.assertEqual(start_call[1]["effort"], EFFORT)
        self.assertEqual(start_call[1]["cwd"], CWD)
        self.assertTrue(no_permission_overrides(start_call[1]))

    def test_refuses_thread_that_already_has_a_turn(self):
        rpc = FakeRpc(**{
            "thread/read": [thread_read()],
            "thread/turns/list": [turns_page(turn(status="completed"))],
        })
        with self.assertRaisesRegex(ValueError, "not empty"):
            send_new(rpc, THREAD_ID, "first prompt", MODEL, EFFORT, CWD)
        self.assertNotIn("thread/resume", [method for method, _ in rpc.calls])

    def test_refuses_turn_added_during_loading(self):
        rpc = self.make_rpc(after=turns_page(turn("raced-turn", "completed")))
        with self.assertRaisesRegex(ValueError, "gained a turn"):
            send_new(rpc, THREAD_ID, "first prompt", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_refuses_permission_snapshot_without_sandbox(self):
        invalid = resumed(sandbox_type="workspaceWrite")
        invalid.pop("sandbox")
        rpc = self.make_rpc(resumed_reply=invalid)
        with self.assertRaisesRegex(PermissionError, "permission/configuration snapshot"):
            send_new(rpc, THREAD_ID, "first prompt", MODEL, EFFORT, CWD)
        self.assertNotIn("turn/start", [method for method, _ in rpc.calls])


if __name__ == "__main__":
    unittest.main()
