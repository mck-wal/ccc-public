"""Read-only verification of turn receipts. Never infer non-delivery from absence."""

from typing import NamedTuple


class Unavailable(Exception):
    """A partial or invalid read cannot count as a completed verification."""


class NativeQueueMatch(NamedTuple):
    turn_id: str
    interleaved: bool


_PAGE_SIZE = 12
_MAX_PAGES = 4


def find(rpc, thread_id, nonce, previous, *, strict=False) -> str | None:
    """The direct send must immediately follow the original turn."""
    return _find(rpc, thread_id, nonce, previous, strict=strict, native_queue=False)


def find_native_queue(rpc, thread_id, nonce, previous, *, strict=False) -> NativeQueueMatch | None:
    """Confirm a queued message and whether another turn advanced before it."""
    if not isinstance(previous, str) or not previous:
        return None
    return _find(rpc, thread_id, nonce, previous, strict=strict, native_queue=True)


def _find(rpc, thread_id, nonce, previous, *, strict, native_queue):
    def unreadable():
        if strict:
            raise Unavailable
        return None
    if not isinstance(thread_id, str) or not thread_id:
        return None
    if not isinstance(nonce, str) or not nonce:
        return None

    response = rpc.call('thread/read', {'threadId': thread_id, 'includeTurns': False})
    thread = response.get('thread') if isinstance(response, dict) else None
    if not isinstance(thread, dict) or thread.get('id') != thread_id:
        return unreadable()

    # Subsequent manual turns can hide a valid receipt from the newest page.
    # Only a native-queue receipt may have intervening turns; its original
    # predecessor must still be visible older than the unique nonce.
    params = {'threadId': thread_id, 'limit': _PAGE_SIZE,
              'sortDirection': 'desc', 'itemsView': 'full'}
    seen_turns, seen_cursors = set(), set()
    candidate = None
    interleaved = False
    for _ in range(_MAX_PAGES):
        page = rpc.call('thread/turns/list', params.copy())
        turns = page.get('data') if isinstance(page, dict) else None
        if not isinstance(turns, list) or len(turns) > _PAGE_SIZE:
            return unreadable()
        for turn in turns:
            turn_id = turn.get('id') if isinstance(turn, dict) else None
            if not isinstance(turn_id, str) or not turn_id or turn_id in seen_turns:
                return unreadable()
            seen_turns.add(turn_id)
            if candidate is not None and not native_queue:
                return candidate if turn_id == previous else None
            if turn_id == previous:
                return NativeQueueMatch(candidate, interleaved) if candidate is not None else None
            items = turn.get('items')
            if not isinstance(items, list):
                return unreadable()
            messages = [item for item in items
                        if isinstance(item, dict) and item.get('type') == 'userMessage']
            if native_queue:
                matches = [item for item in messages if item.get('clientId') == nonce]
                if matches:
                    if len(messages) != 1 or candidate is not None:
                        return unreadable()
                    candidate = turn_id
                elif candidate is not None:
                    interleaved = True
            elif len(messages) == 1 and messages[0].get('clientId') == nonce:
                if not previous:
                    return turn_id
                candidate = turn_id
        cursor = page.get('nextCursor')
        if cursor is None:
            return unreadable() if previous else None
        if not turns or not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
            return unreadable()
        seen_cursors.add(cursor)
        params['cursor'] = cursor
    # No match in a bounded scan cannot release the reservation.
    return unreadable()
