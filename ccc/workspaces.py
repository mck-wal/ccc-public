"""Bind a person once, then follow that person's verified Codex workspace.

Workspace IDs, not plan names, scope the scheduler. Raw user IDs, workspace
IDs, workspace names and email addresses never go in the CCC database.
"""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

from .quota import _bucket

_PLAN_NAMES = {
    "plus": "Plus", "pro": "Pro", "pro_lite": "Pro Lite",
    "pro_5x": "Pro 5×", "pro_20x": "Pro 20×",
    "business": "Business", "team": "Business",
    "business_standard": "Business", "business_premium": "Business",
    "enterprise": "Enterprise", "edu": "Edu", "go": "Go", "free": "Free",
}


class WorkspaceError(PermissionError):
    """Safe to show. Never interpolate any part of an RPC reply into the text."""


def account_key(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        return ""
    return sha256(value.encode("utf-8")).hexdigest()[:16]


def user_key(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        return ""
    return sha256(b"CCC:user:v1\0" + value.encode("utf-8")).hexdigest()


def plan_name(value):
    if not isinstance(value, str):
        return ""
    return _PLAN_NAMES.get(re.sub(r"[-\s]+", "_", value.strip().lower()), "")


def label(key, plan="", keys=()):
    if not key:
        return "工作区待核实"
    size = 4
    while size < len(key) and any(k and k != key and k[-size:] == key[-size:] for k in keys):
        size += 1
    name = plan if plan in _PLAN_NAMES.values() else "工作区"
    return f"{name} · …{key[-size:]}"


def restriction(quota, reply):
    """Describe only explicit reasons from the selected pool. No raw server text."""
    bucket = _bucket(reply, quota.get("pool")) or {}
    if quota.get("state") == "blocked":
        if bucket.get("spendControlReached") is True:
            return "已达到工作区消费上限"
        if bucket.get("rateLimitReachedType") in (
                "workspace_owner_credits_depleted", "workspace_member_credits_depleted"):
            return "工作区点数已用尽"
        full = [title for field, title in (("five_used", "五小时"), ("week_used", "每周"))
                if (quota.get(field) or 0) >= 100]
        if full:
            return "和".join(full) + "额度已用尽"
        return "当前工作区暂不允许使用"
    if quota.get("state") == "unknown":
        if quota.get("five_used") is None:
            return "未确认五小时额度"
        if quota.get("week_used") is None:
            return "未确认每周额度"
    return ""


def legacy_users(home, previous):
    """Prove ownership of a pre-0.52.34 binding without reading conversation text."""
    if not home or not previous:
        return set()
    try:
        path = Path(home) / "state_5.sqlite"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
            db.execute("pragma query_only=on")
            rows = db.execute("""select distinct creator_account_id, creator_user_id
                from threads where creator_account_id is not null and creator_user_id is not null""")
            return {user_key(user) for account, user in rows
                    if account_key(account) == previous and user_key(user)}
    except (OSError, ValueError, sqlite3.Error):
        return set()


def verify_login(identity, owner, replies, pool):
    """The billing route and ALL observed quota snapshots must identify one workspace."""
    if not isinstance(identity, dict) or not account_key(owner):
        raise WorkspaceError("登录身份未核实，已暂停提交")
    account = identity.get("account")
    user = user_key(identity.get("userId"))
    if not isinstance(account, dict) or account.get("type") != "chatgpt" or not user:
        raise WorkspaceError("需要确认当前 ChatGPT 登录用户，已暂停提交")
    route = identity.get("workspaceRouting")
    if route is not None:
        if not isinstance(route, dict) or route.get("chatgptAccountId") not in (None, owner):
            raise WorkspaceError("工作区路由与额度归属不一致，已暂停提交")
    plans = {plan_name(account.get("planType"))}
    for reply in replies:
        if not isinstance(reply, dict) or reply.get("accountId") != owner:
            raise WorkspaceError("采样期间工作区变化，已暂停提交")
        bucket = _bucket(reply, pool)
        if bucket is None:
            raise WorkspaceError("当前工作区未返回指定额度池，已暂停提交")
        plans.add(plan_name(bucket.get("planType")))
    plans.discard("")
    if len(plans) > 1 and not all(p.startswith("Pro") for p in plans):
        raise WorkspaceError("登录套餐和额度套餐尚未同步，已暂停提交")
    return user, max(plans, key=len, default="")


def verify_bound_user(store, identity, owner, replies=()):
    user, plan = verify_login(identity, owner, replies, store.get("pool"))
    if user != store.get("profile_user") or account_key(owner) != store.get("account"):
        raise WorkspaceError("登录用户或工作区已变化，已暂停提交")
    return plan


def reconcile_login(store, home, identity, owner, replies, quota):
    """Authorize a switch, including first upgrade while already in Business."""
    key, pool = quota.get("account"), quota.get("pool")
    if not key or key != account_key(owner) or not replies:
        raise WorkspaceError("无法确认工作区归属，已暂停提交")
    user, plan = verify_login(identity, owner, replies, pool)
    previous = store.get("account")
    bound = store.get("profile_user")
    if bound and user != bound:
        raise WorkspaceError("当前登录用户与原用户不同，请切回原账号")
    if previous and not bound:
        known = legacy_users(home, previous)
        if (known or previous != key) and known != {user}:
            raise WorkspaceError("无法确认旧工作区归属，请先切回原工作区刷新一次")
    return store.activate_workspace(key, pool, user, plan, previous)
