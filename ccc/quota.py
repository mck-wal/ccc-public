"""Read one Codex quota pool and classify its current window state."""
from __future__ import annotations

import hashlib
import math
import time


_ACCOUNT_READ = "account/read"
_RATE_LIMITS_READ = "account/rateLimits/read"
_FIVE_MINUTES = 300
_WEEK_MINUTES = 10080
_IDLE_WINDOW_SECONDS = 5 * 60 * 60
_IDLE_TOLERANCE_SECONDS = 120
_SAMPLE_GAP_SECONDS = 22
_RESET_DRIFT_TOLERANCE_SECONDS = 5
_INVALID = object()


class QuotaAccountChanged(PermissionError):
    """The read-only preflight could not confirm the job's original workspace."""


def _unknown(pool):
    return {
        "account": None,
        "pool": pool,
        "five_used": None,
        "week_used": None,
        "five_reset": None,
        "week_reset": None,
        "state": "unknown",
        "retry_at": None,
    }


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _epoch_seconds(value):
    if type(value) is int:
        return value if 0 <= value < 2**63 else None
    if type(value) is float and math.isfinite(value) and value.is_integer():
        return int(value) if 0 <= value < 2**63 else None
    return None


def _percent(value):
    if type(value) is int:
        if not 0 <= value <= 10000:
            return None
        return float(value)
    if type(value) is not float or not math.isfinite(value) or not 0 <= value <= 10000:
        return None
    # Preserve the raw value. Display rounding must never turn a small positive use into zero.
    return value


def _account_present(reply):
    return isinstance(reply, dict) and isinstance(reply.get("account"), dict)


def _account_hash(account_reply, account_id=None):
    if not _account_present(account_reply):
        return None

    account = account_reply["account"]
    workspace = account_reply.get("workspaceRouting")
    workspace_id = workspace.get("chatgptAccountId") if isinstance(workspace, dict) else None
    email = _text(account.get("email"))
    candidates = (
        _text(account_id),
        _text(account_reply.get("userId")),
        _text(workspace_id),
        email.lower() if email else None,
    )
    identity = next((item for item in candidates if item), None)
    if identity is None:
        return None
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def _bucket(reply, pool):
    if not isinstance(reply, dict):
        return None

    by_id = reply.get("rateLimitsByLimitId")
    if by_id is not None:
        if not isinstance(by_id, dict):
            return None
        selected = by_id.get(pool)
        if selected is not None:
            if not isinstance(selected, dict):
                return None
            bucket_id = selected.get("limitId")
            return selected if bucket_id in (None, pool) else None

    # The legacy single-bucket view is accepted only when it names the requested pool.
    legacy = reply.get("rateLimits")
    if isinstance(legacy, dict) and legacy.get("limitId") == pool:
        return legacy
    return None


def _window(bucket, slot, expected_minutes):
    value = bucket.get(slot)
    if not isinstance(value, dict) or type(value.get("windowDurationMins")) is not int:
        return None
    if value["windowDurationMins"] != expected_minutes:
        return None
    used = _percent(value.get("usedPercent"))
    if used is None:
        return None
    return {"used": used, "reset": _epoch_seconds(value.get("resetsAt"))}


def _snapshot(reply, pool):
    bucket = _bucket(reply, pool)
    if bucket is None:
        return None

    allowed = reply.get("ordinaryUsageAllowed")
    if allowed is not None and type(allowed) is not bool:
        allowed = _INVALID

    spend_control = bucket.get("spendControlReached")
    if spend_control is not None and type(spend_control) is not bool:
        spend_control = _INVALID

    limit_type = bucket.get("rateLimitReachedType")
    if limit_type is not None:
        if not isinstance(limit_type, str) or not limit_type.strip():
            limit_type = _INVALID
        else:
            limit_type = limit_type.strip()

    five = _window(bucket, "primary", _FIVE_MINUTES)
    week = _window(bucket, "secondary", _WEEK_MINUTES)
    # Only accept a reversed pair if BOTH durations are explicit and distinct.
    if five is None and week is None:
        alternate_five = _window(bucket, "secondary", _FIVE_MINUTES)
        alternate_week = _window(bucket, "primary", _WEEK_MINUTES)
        if alternate_five and alternate_week:
            five, week = alternate_five, alternate_week
    return {
        "at": int(time.time()),
        "account_id": _text(reply.get("accountId")),
        "allowed": allowed,
        "spend_control": spend_control,
        "limit_type": limit_type,
        "five": five,
        "week": week,
        "bucket": bucket,
    }


def _full_windows(snapshot):
    return [window for window in (snapshot["five"], snapshot["week"])
            if window is not None and window["used"] >= 100]


def _blocked(snapshot):
    if snapshot is None:
        return False
    limit_type = snapshot["limit_type"]
    return bool(
        snapshot["allowed"] is False
        or snapshot["spend_control"] is True
        or (limit_type is not None and limit_type is not _INVALID)
        or _full_windows(snapshot)
    )


def dispatch_available(reply, pool, owner):
    """A final official gate: a quota event or cached UI sample cannot authorize writing."""
    snap=_snapshot(reply,pool)
    return bool(snap is not None and owner and snap["account_id"]==owner
                and snap["allowed"] is True and snap["spend_control"] is not _INVALID
                and snap["limit_type"] is not _INVALID and not _blocked(snap)
                and snap["five"] is not None and snap["week"] is not None)


def read_for_dispatch(rpc, pool, expected_owner):
    """One official read for a job already selected by the scheduler.

    This does not classify an idle/moving window, publish a quota sample,
    or replace the independent gate immediately before writing the turn.
    """
    pool=_text(pool)
    expected_owner=_text(expected_owner)
    if not pool or not expected_owner:
        raise PermissionError("Job account or quota pool has not been verified")
    reply=rpc.call(_RATE_LIMITS_READ, {"excludeResetCreditDetails": True})
    if not isinstance(reply,dict) or _text(reply.get("accountId"))!=expected_owner:
        raise QuotaAccountChanged("Job account changed while verifying quota")
    snap=_snapshot(reply,pool)
    account=hashlib.sha256(expected_owner.encode("utf-8")).hexdigest()[:16]
    if _blocked(snap):
        return _result(account,pool,snap,"blocked")
    return _result(account,pool,snap,
                   "ready" if dispatch_available(reply,pool,expected_owner) else "unknown")


def _retry_at(snapshot):
    """Return a proven unblock time, or None when any blocking cause has no known reset."""
    full = _full_windows(snapshot)
    candidates = []
    incomplete = False

    for window in full:
        reset = window["reset"]
        if reset is None or reset <= snapshot["at"]:
            incomplete = True
        else:
            candidates.append(reset)

    limit_type = snapshot["limit_type"]
    if limit_type is _INVALID:
        incomplete = True
    elif limit_type == "rate_limit_reached" and not full:
        incomplete = True
    elif limit_type not in (None, "rate_limit_reached"):
        # Workspace credit/usage restrictions do not have a reliably inferable window reset.
        incomplete = True

    if snapshot["spend_control"] is _INVALID:
        incomplete = True
    elif snapshot["spend_control"] is True:
        individual = snapshot["bucket"].get("individualLimit")
        reset = _epoch_seconds(individual.get("resetsAt")) if isinstance(individual, dict) else None
        if reset is None or reset <= snapshot["at"]:
            incomplete = True
        else:
            candidates.append(reset)

    if snapshot["allowed"] is _INVALID:
        incomplete = True
    elif snapshot["allowed"] is False and not full and snapshot["spend_control"] is not True and limit_type is None:
        incomplete = True

    return max(candidates) if candidates and not incomplete else None


def _result(account, pool, snapshot, state="unknown"):
    if snapshot is None:
        return _unknown(pool) | {"account": account}
    five = snapshot["five"]
    week = snapshot["week"]
    result = {
        "account": account,
        "pool": pool,
        "five_used": five["used"] if five is not None else None,
        "week_used": week["used"] if week is not None else None,
        "five_reset": five["reset"] if five is not None else None,
        "week_reset": week["reset"] if week is not None else None,
        "state": state,
        "retry_at": _retry_at(snapshot) if state == "blocked" else None,
    }
    # Persist only a positive, typed billing block, not arbitrary backend text.
    # Its removal can unblock Business even with both windows far below 100%.
    if (state == "blocked" and (snapshot["spend_control"] is True
            or snapshot["limit_type"] in ("workspace_member_credits_depleted",
                                         "workspace_owner_credits_depleted"))):
        result["workspace_cap_blocked"] = True
    return result


def _idle(first, second):
    if first["account_id"] is None or first["account_id"] != second["account_id"]:
        return False
    if first["allowed"] is not True or second["allowed"] is not True:
        return False
    if first["five"] is None or second["five"] is None or first["week"] is None or second["week"] is None:
        return False

    elapsed = second["at"] - first["at"]
    first_reset = first["five"]["reset"]
    second_reset = second["five"]["reset"]
    if (first_reset is None or second_reset is None
            or first["week"]["reset"] is None or second["week"]["reset"] is None
            or elapsed < 20):
        return False

    return (
        first["five"]["used"] == 0
        and second["five"]["used"] == 0
        and first["week"]["used"] < 100
        and second["week"]["used"] < 100
        and abs(first_reset - first["at"] - _IDLE_WINDOW_SECONDS) < _IDLE_TOLERANCE_SECONDS
        and abs(second_reset - second["at"] - _IDLE_WINDOW_SECONDS) < _IDLE_TOLERANCE_SECONDS
        and abs((second_reset - first_reset) - elapsed) <= _RESET_DRIFT_TOLERANCE_SECONDS
    )


def read(rpc, pool="codex") -> dict:
    """Read account identity and one explicit quota pool.

    `idle` is returned only after two unchanged zero-use observations prove a fresh
    five-hour window. A single zero percentage is insufficient because older
    clients rounded usage for display. `blocked` means the backend denies ordinary
    usage, reports a spend/rate restriction, or a selected window is at least 100%.
    """
    selected_pool = pool.strip() if isinstance(pool, str) else None
    if not selected_pool:
        return _unknown(selected_pool)

    try:
        account_reply = rpc.call(_ACCOUNT_READ, {})
    except Exception:
        account_reply = None

    try:
        usage_reply = rpc.call(_RATE_LIMITS_READ, {"excludeResetCreditDetails": True})
    except Exception:
        return _unknown(selected_pool)

    first = _snapshot(usage_reply, selected_pool)
    account = _account_hash(account_reply, first["account_id"] if first is not None else None)
    if first is None or not _account_present(account_reply):
        return _result(account, selected_pool, first)

    if _blocked(first):
        return _result(account, selected_pool, first, "blocked")
    if first["allowed"] is not True or first["spend_control"] is _INVALID or first["limit_type"] is _INVALID:
        return _result(account, selected_pool, first)
    if first["five"] is None or first["week"] is None:
        return _result(account, selected_pool, first)
    if first["five"]["used"] > 0:
        return _result(account, selected_pool, first, "active")

    # A true idle state requires accountId from both backend snapshots, plus the
    # reset countdown moving with wall time. Missing accountId is deliberately unknown.
    if first["account_id"] is None or first["five"]["reset"] is None or first["week"]["reset"] is None:
        return _result(account, selected_pool, first)

    wait=getattr(rpc,"wait_for_shutdown",None)
    if wait is None:
        time.sleep(_SAMPLE_GAP_SECONDS)
    elif wait(_SAMPLE_GAP_SECONDS):
        return _result(account, selected_pool, first)
    try:
        second_reply = rpc.call(_RATE_LIMITS_READ, {"excludeResetCreditDetails": True})
    except Exception:
        return _result(account, selected_pool, first)

    second = _snapshot(second_reply, selected_pool)
    if second is None or second["account_id"] != first["account_id"]:
        return _result(account, selected_pool, first)

    latest_account = _account_hash(account_reply, second["account_id"])
    if _blocked(second):
        return _result(latest_account, selected_pool, second, "blocked")
    if second["allowed"] is not True or second["spend_control"] is _INVALID or second["limit_type"] is _INVALID:
        return _result(latest_account, selected_pool, second)
    if second["five"] is None or second["week"] is None:
        return _result(latest_account, selected_pool, second)
    if second["five"]["used"] > 0:
        return _result(latest_account, selected_pool, second, "active")

    if _idle(first, second):
        # Preserve the actual observation bounds, not just a cached UI label.
        # Only fresh, drift-proven samples can retire a missing receipt from
        # an entirely earlier five-hour window.
        return _result(latest_account, selected_pool, second, "idle") | {
            "idle_observed_from":first["at"], "idle_observed_to":second["at"]}

    first_reset = first["five"]["reset"]
    second_reset = second["five"]["reset"]
    # A repeated *expired* timestamp or two near-simultaneous reads (sleep
    # interrupted, clock changed) cannot prove a live zero-use window.
    if (first_reset is not None and second_reset is not None
            and second["at"]-first["at"]>=20 and first["at"]<first_reset and second["at"]<second_reset
            and first_reset<=first["at"]+_IDLE_WINDOW_SECONDS+_IDLE_TOLERANCE_SECONDS
            and second_reset<=second["at"]+_IDLE_WINDOW_SECONDS+_IDLE_TOLERANCE_SECONDS
            and second["week"]["reset"] is not None and abs(first_reset-second_reset)<=_RESET_DRIFT_TOLERANCE_SECONDS):
        return _result(latest_account, selected_pool, second, "active")
    return _result(latest_account, selected_pool, second)
