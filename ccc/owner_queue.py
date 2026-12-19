"""Conservative, bounded checks for an original Codex owner's queue."""
from .sessions import _call


def confirmed_successor(rpc, thread_id, previous, observed):
    """Prove order from Codex's newest-first history, never from unequal IDs."""
    if not thread_id or not previous or not observed or previous == observed:
        return False
    params = {"threadId": thread_id, "limit": 12, "sortDirection": "desc"}
    seen_turns, seen_cursors = set(), set()
    for page_number in range(4):
        page = _call(rpc, "thread/turns/list", params.copy())
        entries = page.get("data")
        if not isinstance(entries, list) or not entries or len(entries) > 12:
            return False
        ids = [row.get("id") if isinstance(row, dict) else None for row in entries]
        if (any(not isinstance(i, str) or not i for i in ids)
                or len(set(ids)) != len(ids) or seen_turns.intersection(ids)):
            return False
        if page_number == 0 and ids[0] != observed:
            return False
        if previous in ids:
            return True
        seen_turns.update(ids)
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            return False
        seen_cursors.add(cursor)
        params["cursor"] = cursor
    return False


def locate(rpc, record):
    """Find only our exact pending text/nonce, without touching other items.

    An empty or truncated view cannot prove non-delivery; absence remains
    informational only. Multiple matches or malformed results are unverified.
    """
    page = _call(rpc, "thread/queue/list", {"threadId":record["thread"], "limit":64})
    rows = page.get("data")
    if not isinstance(rows, list) or page.get("nextCursor") is not None or len(rows) > 64:
        return "unavailable", None
    matching = []
    identifiers = set()
    for row in rows:
        if not isinstance(row,dict):
            return "unavailable", None
        queue_id = row.get("id")
        if (not isinstance(queue_id,str) or not queue_id or len(queue_id)>128
                or queue_id in identifiers):
            return "unavailable", None
        identifiers.add(queue_id)
        if row.get("clientUserMessageId") != record["nonce"]:
            continue
        items = row.get("input")
        if (record.get("native_queue_id") not in (None,"",queue_id)
                or not isinstance(items,list) or len(items)!=1
                or not isinstance(items[0],dict)
                or items[0].get("type")!="text" or items[0].get("text")!=record["prompt"]
                or items[0].get("text_elements",[])!=[]):
            return "unavailable", None
        matching.append(queue_id)
    if len(matching)>1:
        return "unavailable", None
    return ("queued", matching[0]) if matching else ("absent", None)


def withdraw(rpc, record, queue_id, owner):
    """Withdraw our queued copy only, and only under the still-verified account."""
    identity = _call(rpc, "account/rateLimits/read", {}).get("accountId")
    if not owner or identity != owner:
        return False
    # The UI can edit queued text under the same ID. Reconfirm the nonce
    # and exact text at the write boundary, not only earlier in polling.
    if locate(rpc,record) != ("queued",queue_id):
        return False
    return _call(rpc, "thread/queue/delete", {
        "threadId":record["thread"], "queuedSubmissionId":queue_id,
    }).get("deleted") is True
