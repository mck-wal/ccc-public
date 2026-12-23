"""Worker-side local usage snapshot. This module must not touch Tk."""
from dataclasses import dataclass
from contextlib import nullcontext
import re
from time import monotonic

from .account_stats import combine_usage

_FIELDS = (
    "turn", "thread_id", "title", "model", "role", "ts", "input", "cached",
    "output", "reasoning", "total", "duration_ms", "first_ms", "account_key", "usage_status",
)


def normalise_parents(parents):
    if not hasattr(parents, "items"):
        return {}
    result = {}
    for child, parent in parents.items():
        child = str(child or "").strip()
        parent = str(parent or "").strip()
        if child and parent and child != parent:
            result[child] = parent
    return result


@dataclass
class Snapshot:
    parents: dict
    history: list
    quota: dict | None
    account: str
    attribution: tuple
    combined: list
    row_signature: tuple
    warnings: tuple


ACCOUNT_PREVIEW_AFTER = 1.0


def read_snapshot(store, loader, stop, partial=None):
    """Take a complete point-in-time snapshot outside the Tk event loop."""
    loader.request()
    # A primary read failure must not be translated into a success with zero rows.
    rows = [dict(row) for row in store.usage_rows(since=0)]

    def optional(name, read, default):
        try:
            return read(), ""
        except Exception as exc:
            return default, f" · {name}读取失败（{type(exc).__name__}）"

    # Production Store serializes its SQLite reads; only plain detached data
    # is passed back.
    with store.lock if hasattr(type(store),"workspace_plans") else nullcontext():
        parents,pnote = optional("子代理关系",lambda: normalise_parents(store.parents()),{})
        history,hnote = optional("额度历史",lambda: [dict(r) for r in store.history(since=0)],[])
        quota,qnote = optional("当前额度",lambda: store.get("quota"),None)
    quota = dict(quota) if isinstance(quota, dict) else None
    account = (quota or {}).get("account")
    account = account if isinstance(account,str) and re.fullmatch(r"[0-9a-fA-F]{16}",account) else ""
    def snapshot(attribution):
        owners,extras,_,_ = attribution
        combined = combine_usage(rows, owners or {}, extras)
        row_signature = tuple(tuple(r.get(k) for k in _FIELDS) for r in combined)
        return Snapshot(parents,history,quota,account,attribution,combined,row_signature,(pnote,hnote,qnote))

    started = monotonic()
    deadline = started+30
    while True:
        attribution = loader.snapshot()
        owners, extras, loading, version = attribution
        if not loading:
            break
        # Scope is machine-wide only; a slow auxiliary source must not hide
        # already-recorded usage or present a partial zero as a final value.
        if partial and rows and monotonic()-started>=ACCOUNT_PREVIEW_AFTER:
            partial(snapshot((None,[],True,0)))
            partial=None
        if stop.wait(.12):
            raise InterruptedError("Page closed")
        if monotonic() >= deadline:
            raise TimeoutError("Account lookup still pending")
    if stop.is_set():
        raise InterruptedError("Page closed")
    return snapshot(attribution)


def load_into_queue(store, loader, stop, results):
    """Standalone thread target: no window, bound UI method, or Tk callback."""
    def publish(stage, data=None, error=""):
        if not stop.is_set():
            results.put((stage, data, error))

    try:
        snapshot = read_snapshot(store, loader, stop, lambda data: publish("partial", data))
        publish("complete", snapshot)
    except Exception as exc:
        publish("failed", error=type(exc).__name__)
