"""Codex app-server thread lifecycle helpers.

Approval and network settings are inherited. Only the exact saved legacy
workspace-write roots can be reapplied explicitly; every resumed scope is checked
against the saved policy before a prompt is sent.
"""
from __future__ import annotations

import re
from .catalog import model_route
from .guard import valid_approval, workspace_resume_params
from .paths import same_path as _same_path
from .rpc import RpcError, TransportError


class LoadInterrupted(TransportError):
    """Connection lost while reading or loading a thread, before turn/start."""


_QUOTA_CODES = frozenset({
    "sessionBudgetExceeded",
    "usageLimitExceeded",
    "usage_limit_exceeded",
    "apiKeySpendLimitExceeded",
    "projectSpendLimitExceeded",
    "organizationSpendLimitExceeded",
})
_SANDBOX_TYPES = frozenset({
    "dangerFullAccess",
    "readOnly",
    "externalSandbox",
    "workspaceWrite",
})
_APPROVAL_REVIEWERS = frozenset({"user", "auto_review", "guardian_subagent"})


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _call(rpc, method: str, params: dict) -> dict:
    try:
        result = rpc.call(method, params)
    except (TransportError, ConnectionError, TimeoutError) as exc:
        if method in ("thread/read","thread/turns/list","thread/resume"):
            raise LoadInterrupted("Cannot load the thread") from exc
        raise
    if not isinstance(result, dict):
        raise RuntimeError(f"{method} returned a non-object result")
    return result


def _error_code(value):
    """Read only structured Codex error variants. Never infer quota from message text."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return None
    nested = value.get("codexErrorInfo",value.get("codex_error_info"))
    if "codexErrorInfo" in value and "codex_error_info" in value and nested!=value["codex_error_info"]:
        return None
    if nested is not None:
        found = _error_code(nested)
        if found:
            return found
    for key in ("code", "type", "kind", "tag", "variant"):
        tag = value.get(key)
        if isinstance(tag, str) and tag:
            return tag
    if len(value) == 1:
        key = next(iter(value))
        if isinstance(key, str) and key:
            return key
    return None


TRANSIENT = {"httpConnectionFailed", "responseStreamConnectionFailed",
             "responseStreamDisconnected", "serverOverloaded", "internalServerError",
             "rateLimitExceeded", "flexUnavailable", "responseTooManyFailedAttempts"}

_ALIASES={re.sub(r"(?<!^)(?=[A-Z])","_",code).lower():code for code in
          (TRANSIENT|_QUOTA_CODES|{"contextWindowExceeded","modelNotFound","sandboxError",
                                    "tooManyDenials"}) if "_" not in code}

def failure_kind(code):
    if not isinstance(code,str):
        return "failed"
    code=_ALIASES.get(code,code)
    if code in TRANSIENT:
        return "network"
    return {"unauthorized":"auth", "contextWindowExceeded":"context",
            "modelNotFound":"model", "sandboxError":"permission",
            "tooManyDenials":"permission","usageLimitExceeded":"quota",
            "usage_limit_exceeded":"quota"}.get(code,"budget" if code in _QUOTA_CODES else "failed")

def _turn_status(turn: dict) -> str:
    status = turn.get("status")
    if status == "inProgress":
        return "running"
    if status == "completed":
        from .outcome import blocked
        return "runtime" if blocked(turn.get("items")) else "completed"
    if status in ("interrupted", "failed"):
        error = turn.get("error")
        kind=failure_kind(_error_code(error)) if isinstance(error,dict) else "failed"
        return "stopped" if status=="interrupted" and kind not in ("quota","budget") else kind
    return "unknown"


def _read_latest(rpc, thread_id: str):
    metadata = _call(rpc, "thread/read", {"threadId": thread_id, "includeTurns": False})
    thread = metadata.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        return None, None
    page = _call(rpc, "thread/turns/list", {
        "threadId": thread_id,
        "limit": 1,
        "sortDirection": "desc",
    })
    turns = page.get("data")
    if not isinstance(turns, list):
        return thread, None
    if not turns:
        return thread, []
    latest = turns[0]
    if not isinstance(latest, dict) or not isinstance(latest.get("id"), str) or not latest["id"]:
        return thread, None
    return thread, latest


def inspect_thread(rpc, thread_id) -> dict:
    """Return the latest turn state and the thread's current model/workspace settings."""
    thread_id = _text(thread_id, "thread_id")
    thread, latest = _read_latest(rpc, thread_id)
    result = {
        "thread_id": thread_id,
        "turn_id": None,
        "status": "unknown",
        "cwd": thread.get("cwd") if isinstance(thread, dict) else None,
        "model": thread.get("model") if isinstance(thread, dict) else None,
        "effort": thread.get("reasoningEffort") if isinstance(thread, dict) else None,
    }
    if thread is None:
        return result
    if latest == []:
        result["status"] = "empty"
    elif isinstance(latest, dict):
        result["turn_id"] = latest["id"]
        result["status"] = _turn_status(latest)
    return result


def _permission_snapshot(resumed: dict, thread_id: str, *, require_profile: bool) -> None:
    """Validate that app-server returned the saved permission state without overriding it."""
    thread = resumed.get("thread")
    if not isinstance(thread, dict) or thread.get("id") != thread_id:
        raise PermissionError("Codex did not confirm the resumed thread identity")

    required = ("sandbox", "approvalPolicy", "approvalsReviewer", "cwd", "model")
    if any(key not in resumed for key in required):
        raise PermissionError("Codex omitted part of the thread permission/configuration snapshot")

    sandbox = resumed.get("sandbox")
    if (not isinstance(sandbox, dict) or not isinstance(sandbox.get("type"), str)
            or sandbox["type"] not in _SANDBOX_TYPES):
        raise PermissionError("Codex returned an unknown or incomplete sandbox policy")

    policy = resumed.get("approvalPolicy")
    if not valid_approval(policy):
        if isinstance(policy, str):
            raise PermissionError("Codex returned an unknown approval policy")
        if isinstance(policy, dict):
            raise PermissionError("Codex returned an incomplete granular approval policy")
        raise PermissionError("Codex did not confirm the approval policy")

    reviewer = resumed.get("approvalsReviewer")
    if not isinstance(reviewer, str) or reviewer not in _APPROVAL_REVIEWERS:
        raise PermissionError("Codex returned an unknown approval reviewer")

    if require_profile and "activePermissionProfile" not in resumed:
        raise PermissionError("Codex did not report the active permission profile")
    if "activePermissionProfile" in resumed:
        profile = resumed["activePermissionProfile"]
        if profile is not None and (
            not isinstance(profile, dict)
            or not isinstance(profile.get("id"), str)
            or not profile["id"]
            or (profile.get("extends") is not None and not isinstance(profile.get("extends"), str))
        ):
            raise PermissionError("Codex returned an invalid active permission profile")


def _assert_thread_config(state: dict, model: str, effort: str, cwd: str) -> None:
    if state.get("model") != model:
        raise ValueError("thread model does not match the requested model")
    if not _same_path(state.get("cwd"), cwd):
        raise ValueError("thread working directory does not match the requested directory")
    if state.get("effort") != effort:
        raise ValueError("thread reasoning effort does not match the requested effort")


def _assert_resumed_config(resumed: dict, model: str, effort: str, cwd: str) -> None:
    if resumed.get("model") != model:
        raise ValueError("Codex resumed a different model. Refusing an implicit model change")
    if not _same_path(resumed.get("cwd"), cwd):
        raise ValueError("Codex resumed a different working directory")
    if "reasoningEffort" not in resumed or resumed.get("reasoningEffort") != effort:
        raise ValueError("Codex could not confirm the original reasoning effort")
    thread = resumed["thread"]
    if thread.get("model") is not None and thread.get("model") != model:
        raise ValueError("resumed thread metadata reports a different model")
    if thread.get("cwd") is not None and not _same_path(thread.get("cwd"), cwd):
        raise ValueError("resumed thread metadata reports a different working directory")


def _turn_receipt(started: dict, thread_id: str, previous_turn_id=None) -> dict:
    turn = started.get("turn")
    turn_id = turn.get("id") if isinstance(turn, dict) else None
    if not isinstance(turn_id, str) or not turn_id or turn_id == previous_turn_id:
        raise RuntimeError("Codex returned an invalid or unchanged turn id")
    return {"thread_id": thread_id, "turn_id": turn_id}


def _start_turn(rpc, thread_id: str, prompt: str, model: str, effort: str, cwd: str,
                previous_turn_id=None) -> dict:
    before=getattr(rpc,"before_turn",None)
    identity={"clientUserMessageId":before()} if callable(before) else {}
    started = _call(rpc, "turn/start", {
        **identity,
        "threadId": thread_id,
        "input": [{"type": "text", "text": prompt}],
        **({"model": model} if model is not None else {}),
        **({"effort": effort} if effort is not None else {}),
        "cwd": cwd,
    })
    return _turn_receipt(started, thread_id, previous_turn_id)


def resume(rpc, thread_id, expected_turn_id, prompt, model, effort, cwd) -> dict:
    """Resume a quota-interrupted latest turn while retaining its saved permission state."""
    expected="network" if getattr(rpc,"network_turn",None)==expected_turn_id else "quota"
    return _send_original(rpc,thread_id,expected_turn_id,prompt,model,effort,cwd,expected)


def _require_empty_owner_queue(rpc, thread_id):
    pending = _call(rpc,"thread/queue/list",{"threadId":thread_id,"limit":1})
    if pending.get("data")!=[] or pending.get("nextCursor") is not None:
        raise ValueError("原会话已有排队消息或无法确认，预约正文未发送")


def send_followup(rpc, thread_id, expected_turn_id, prompt, model, effort, cwd):
    """One explicit appointment for an exact completed original; never an automatic resume."""
    if not callable(getattr(rpc,"before_turn",None)):
        raise ValueError("原会话预约需要可持久化回执")
    return _send_original(rpc,thread_id,expected_turn_id,prompt,model,effort,cwd,"completed")


def _send_original(rpc, thread_id, expected_turn_id, prompt, model, effort, cwd, expected):
    thread_id = _text(thread_id, "thread_id")
    expected_turn_id = _text(expected_turn_id, "expected_turn_id")
    prompt = _text(prompt, "prompt")
    model = _text(model, "model")
    effort = _text(effort, "effort")
    cwd = _text(cwd, "cwd")

    before = inspect_thread(rpc, thread_id)
    if before["turn_id"] != expected_turn_id:
        raise ValueError("latest turn id changed. Refusing to resume a different turn")
    if before["status"] != expected:
        raise ValueError("latest turn is not completed" if expected=="completed" else "latest turn is not a confirmed quota interruption")
    if expected=="completed":
        _require_empty_owner_queue(rpc,thread_id)
    _assert_thread_config(before, model, effort, cwd)

    # Reapply only the exact managed write roots proven by Watch. Approval and
    # network settings remain inherited, and the saved policy is still verified below.
    resume_params = {"threadId": thread_id, "excludeTurns": True}
    saved_permissions = getattr(rpc, "saved_permissions", None)
    workspace_params = workspace_resume_params(saved_permissions, cwd)
    if workspace_params is not None:
        resume_params.update(workspace_params)
    resumed = _call(rpc, "thread/resume", resume_params)
    _permission_snapshot(resumed, thread_id, require_profile=True)
    from .guard import verify
    verify(*saved_permissions, resumed)
    _assert_resumed_config(resumed, model, effort, cwd)

    if expected=="completed":
        _require_empty_owner_queue(rpc,thread_id)
    after = inspect_thread(rpc, thread_id)
    if after["turn_id"] != expected_turn_id or after["status"] != expected:
        raise ValueError("thread changed while loading. Refusing to resume a stale turn")
    _assert_thread_config(after, model, effort, cwd)
    return _start_turn(rpc, thread_id, prompt, model, effort, after["cwd"], expected_turn_id)


class ResumeQueueUnavailable(RuntimeError):
    """The original desktop queue cannot safely accept a fallback submission."""


def enqueue_resume(rpc, thread_id, expected_turn_id, prompt, model, effort, cwd) -> str:
    """Give one quota-resume prompt to its native owner without claiming its writer.

    The returned queue ID confirms admission, not execution. A caller must keep
    its reserved receipt until the exact client message appears in a real turn.
    """
    thread_id = _text(thread_id, "thread_id")
    expected_turn_id = _text(expected_turn_id, "expected_turn_id")
    prompt = _text(prompt, "prompt")
    model = _text(model, "model")
    effort = _text(effort, "effort")
    cwd = _text(cwd, "cwd")
    if model_route(model) != "native" or getattr(rpc, "network_turn", None):
        raise ResumeQueueUnavailable("Desktop queue fallback requires a native quota interruption")

    reserve = getattr(rpc, "before_turn", None)
    if not callable(reserve):
        raise ResumeQueueUnavailable("Desktop queue admission requires a durable receipt")

    def verify_original():
        original, latest = _read_latest(rpc, thread_id)
        # The supported native owner's queue watcher wakes on a failed turn,
        # not an interrupted turn, even if both expose a quota error.
        if (not isinstance(original, dict) or not isinstance(latest, dict)
                or latest.get("id") != expected_turn_id or _turn_status(latest) != "quota"):
            raise ValueError("Latest turn is not the original confirmed quota failure")
        if latest.get("status") != "failed":
            raise ResumeQueueUnavailable("Codex requires writer release for an interrupted turn")
        _assert_thread_config({
            "model": original.get("model"), "effort": original.get("reasoningEffort"),
            "cwd": original.get("cwd"),
        }, model, effort, cwd)

    verify_original()
    try:
        pending = _call(rpc, "thread/queue/list", {"threadId": thread_id, "limit": 1})
    except (RuntimeError, ConnectionError, TimeoutError) as exc:
        raise ResumeQueueUnavailable("Could not verify the original desktop queue") from exc
    if pending.get("data") != [] or pending.get("nextCursor") is not None:
        raise ResumeQueueUnavailable("The original desktop queue is not confirmed empty")
    verify_original()

    # All preflight checks are read-only. Reserve just before the only write;
    # no exception from that write or its readback authorizes another enqueue.
    nonce = _text(reserve(), "clientUserMessageId")
    submitted = _call(rpc, "thread/queue/add", {
        "threadId": thread_id, "clientUserMessageId": nonce,
        "input": [{"type": "text", "text": prompt}],
    })
    row = submitted.get("queuedSubmission")
    queue_id = row.get("id") if isinstance(row, dict) else None
    items = row.get("input") if isinstance(row, dict) else None
    if (not isinstance(queue_id, str) or not queue_id.strip() or queue_id != queue_id.strip() or len(queue_id) > 128
            or row.get("clientUserMessageId") != nonce
            or not isinstance(items, list) or len(items) != 1
            or not isinstance(items[0], dict)
            or items[0].get("type") != "text" or items[0].get("text") != prompt
            or not set(items[0]) <= {"type", "text", "text_elements"}
            or items[0].get("text_elements", []) != []):
        raise RuntimeError("Native queue returned an invalid or mismatched receipt")
    return queue_id


def create(rpc, title, cwd, model, effort) -> str:
    """Create and name an empty thread using Codex's normal permission defaults."""
    title = _text(title, "title")
    cwd = _text(cwd, "cwd")
    model = _text(model, "model")
    _text(effort, "effort")  # Applied by send_new; thread/start has no typed effort field.

    started = _call(rpc, "thread/start", {
        "cwd": cwd,
        "model": model,
        "ephemeral": False,
        "allowProviderModelFallback": False,
    })
    thread = started.get("thread")
    thread_id = thread.get("id") if isinstance(thread, dict) else None
    if not isinstance(thread_id, str) or not thread_id:
        raise RuntimeError("Codex did not return a thread id")
    if started.get("model") != model:
        raise ValueError("Codex did not create the requested model. Refusing an implicit model change")
    if not _same_path(started.get("cwd"), cwd):
        raise ValueError("Codex did not create the thread in the requested working directory")
    if thread.get("cwd") is not None and not _same_path(thread.get("cwd"), cwd):
        raise ValueError("Codex thread metadata reports a different working directory")
    if thread.get("model") is not None and thread.get("model") != model:
        raise ValueError("Codex thread metadata reports a different model")

    on_created=getattr(rpc,"on_created",None)
    if callable(on_created):
        on_created(thread_id)
    _call(rpc, "thread/settings/update", {"threadId": thread_id, "effort": effort})
    _call(rpc, "thread/name/set", {"threadId": thread_id, "name": title})
    verified = _call(rpc, "thread/read", {"threadId": thread_id, "includeTurns": False})
    saved = verified.get("thread")
    if not isinstance(saved, dict) or saved.get("id") != thread_id:
        raise RuntimeError("Codex could not verify the created thread")
    if saved.get("model") != model or saved.get("reasoningEffort") != effort:
        raise ValueError("Codex did not persist the requested model and reasoning effort")
    if not _same_path(saved.get("cwd"), cwd):
        raise ValueError("Codex did not persist the requested working directory")
    return thread_id


def send_new(rpc, thread_id, prompt, model, effort, cwd, *, inherit_model=False, inherit_effort=False) -> dict:
    """Load an empty thread, confirm it remains empty, then submit its first turn."""
    thread_id = _text(thread_id, "thread_id")
    prompt = _text(prompt, "prompt")
    model = _text(model, "model")
    effort = _text(effort, "effort")
    cwd = _text(cwd, "cwd")

    before = inspect_thread(rpc, thread_id)
    if before["status"] != "empty" or before["turn_id"] is not None:
        raise ValueError("new thread is not empty")
    _assert_thread_config(before, model, effort, cwd)

    resumed = _call(rpc, "thread/resume", {"threadId": thread_id, "excludeTurns": True})
    _permission_snapshot(resumed, thread_id, require_profile=False)
    _assert_resumed_config(resumed, model, effort, cwd)
    thread = resumed["thread"]
    if thread.get("model") is not None and thread.get("model") != model:
        raise ValueError("loaded thread metadata reports a different model")
    if thread.get("cwd") is not None and not _same_path(thread.get("cwd"), cwd):
        raise ValueError("loaded thread metadata reports a different working directory")

    after = inspect_thread(rpc, thread_id)
    if after["status"] != "empty" or after["turn_id"] is not None:
        raise ValueError("thread gained a turn while loading. Refusing to overwrite it")
    _assert_thread_config(after, model, effort, cwd)
    return _start_turn(rpc, thread_id, prompt, None if inherit_model else model,
                       None if inherit_effort else effort, after["cwd"])



def _fresh_appointments(rpc):
    """Proof is in memory and belongs to this exact live official connection."""
    if not hasattr(rpc, "_ccc_appointment_threads"):
        rpc._ccc_appointment_threads = {}
    return rpc._ccc_appointment_threads


def create_appointment(rpc, title, cwd, model, effort) -> str:
    """Create an empty thread without waking a model or forcing native defaults."""
    cwd = _text(cwd, "cwd")
    for value, field in ((title, "title"), (model, "model"), (effort, "effort")):
        if value != "":
            _text(value, field)
    if not model and effort:
        raise ValueError("Choose a model before overriding reasoning effort")
    if model and model_route(model) != "native":
        raise ValueError("Only an independently verified native model route can start here")
    started = _call(rpc, "thread/start", {
        "cwd": cwd,
        **({"model": model} if model else {}),
        "ephemeral": False,
        "allowProviderModelFallback": False,
    })
    thread = started.get("thread")
    thread_id = thread.get("id") if isinstance(thread, dict) else None
    if not isinstance(thread_id, str) or not thread_id:
        raise RuntimeError("Codex did not return a thread id")
    chosen_model = started.get("model")
    _permission_snapshot(started, thread_id, require_profile=False)
    if (thread.get("ephemeral") is not False or started.get("modelProvider") != "openai"
            or model_route(chosen_model) != "native" or model and model != chosen_model
            or not _same_path(started.get("cwd"), cwd)
            or not _same_path(thread.get("cwd"), cwd)):
        raise ValueError("Codex did not create an appointment with the expected model and workspace")

    on_created = getattr(rpc, "on_created", None)
    if callable(on_created):
        on_created(thread_id)
    if effort:
        _call(rpc, "thread/settings/update", {"threadId": thread_id, "effort": effort})
    _fresh_appointments(rpc)[thread_id] = (chosen_model, cwd, thread.get("path"))
    return thread_id


def appointment_settings(rpc, thread_id, model, effort, cwd) -> dict:
    """Verify new-thread identity and settings before sending the first message."""
    thread_id = _text(thread_id, "thread_id")
    metadata = _call(rpc, "thread/read", {"threadId": thread_id, "includeTurns": False})
    thread = metadata.get("thread")
    expected = _fresh_appointments(rpc).get(thread_id)
    if (not isinstance(thread, dict) or thread.get("id") != thread_id
            or thread.get("ephemeral") is not False or thread.get("modelProvider") != "openai"
            or model_route(thread.get("model")) != "native"
            or not _same_path(thread.get("cwd"), cwd)
            or (model and thread["model"] != model)
            or (effort and thread.get("reasoningEffort") != effort)
            or expected is not None and (expected[0] != thread["model"] or not _same_path(expected[1], cwd))):
        raise ValueError("Codex could not verify the appointment model, identity or workspace")
    actual_effort = _text(thread.get("reasoningEffort"), "reasoningEffort")
    path = thread.get("path")
    pristine = (expected is not None and thread.get("status") == {"type": "idle"}
                and thread.get("preview") == "" and thread.get("turns") == [])
    if "path" in thread and path is None:
        # Unmaterialized is NOT inferred from a generic list/resume error.
        if not pristine or thread.get("canAcceptDirectInput") is False:
            raise ValueError("Codex could not prove the brand-new appointment was still empty")
        unmaterialized = True
    else:
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Codex did not confirm appointment persistence state")
        try:
            page = _call(rpc, "thread/turns/list", {
                "threadId": thread_id, "limit": 1, "sortDirection": "desc",
            })
        except RpcError as exc:
            # Recent official builds report a planned JSONL path during
            # thread/start, before the first input materializes the history.
            # Only this exact server response, from this same connection and
            # matching the verified idle shell, can establish that condition.
            unmaterialized_error = (
                f"Codex RPC thread/turns/list failed (code -32600): thread {thread_id} "
                "is not materialized yet; thread/turns/list is unavailable before first user message"
            )
            if (type(exc) is not RpcError or str(exc) != unmaterialized_error
                    or not pristine or thread.get("canAcceptDirectInput") is not True
                    or not _same_path(expected[2], path)):
                raise
            unmaterialized = True
        else:
            if page.get("data") != [] or page.get("nextCursor") is not None:
                raise ValueError("The appointment thread already has input or history is incomplete")
            unmaterialized = False
    return {"model":thread["model"],"effort":actual_effort,"cwd":thread["cwd"],"unmaterialized":unmaterialized}


def send_appointment(rpc, thread_id, prompt, model, effort, cwd, *, inherit_model, inherit_effort) -> dict:
    """Submit exactly one first message on a verified fresh or durable thread."""
    actual = appointment_settings(rpc, thread_id, model, effort, cwd)
    if not actual["unmaterialized"]:
        result = send_new(rpc, thread_id, prompt, model, effort, cwd,
                          inherit_model=inherit_model, inherit_effort=inherit_effort)
    else:
        result = _start_turn(rpc,thread_id,_text(prompt,"prompt"),
                             None if inherit_model else model, None if inherit_effort else effort, actual["cwd"])
    _fresh_appointments(rpc).pop(thread_id,None)
    return result


def name_appointment(rpc, thread_id, title):
    """Apply an explicit name only after the first turn has a durable receipt."""
    _call(rpc,"thread/name/set",{"threadId":_text(thread_id,"thread_id"),"name":_text(title,"title")})
