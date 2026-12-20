"""Read-only account ownership and bounded anonymous usage extras."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
import threading
import time
from pathlib import Path

if __package__:
    from .account_stats import anonymous_turn_key
else:
    from account_stats import anonymous_turn_key

# Each call is intended for a background worker and does bounded work only.
_MIN_INTERVAL = 180.0
_MAX_ENTRIES_PER_CALL = 256
_MAX_FILES_PER_CALL = 8
_MAX_BYTES_PER_CALL = 16 * 1024 * 1024
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_CACHE_FILES = 3000
_MAX_CACHE_ROWS = 100_000
_MAX_DEPTH = 8
_VALID_THREAD = re.compile(
    r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:\.\d+)?Z?-"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-"
    r"[89aAbB][0-9a-fA-F]{3}-[0-9a-fA-F]{12})\.jsonl(?:\.zst)?$"
)
_TOKEN_FIELDS = (
    ("input", "input_tokens"),
    ("cached", "cached_input_tokens"),
    ("output", "output_tokens"),
    ("reasoning", "reasoning_output_tokens"),
    ("total", "total_tokens"),
)
_LOCK = threading.Lock()
# Paths and file signatures are deliberately process-local; no sidecar is written.
_CACHE: dict[str, dict] = {}
_SCANNERS: dict[str, "_Traversal"] = {}
_LAST_RUN: dict[str, float] = {}


def _codex_home(home=None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def _read_index(home):
    """Return (success, owners, every indexed thread id); never partial."""
    try:
        database = home / "state_5.sqlite"
        if not database.is_file():
            return False, {}, set()
        connection = sqlite3.connect(
            database.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2
        )
        try:
            connection.execute("PRAGMA query_only=ON")
            connection.execute("PRAGMA busy_timeout=200")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
            if not {"id", "creator_account_id"}.issubset(columns):
                return False, {}, set()
            rows = connection.execute(
                "SELECT id, creator_account_id FROM threads"
            ).fetchall()
        finally:
            connection.close()
    except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
        return False, {}, set()

    owners: dict[str, str] = {}
    indexed: set[str] = set()
    for thread_id, account_id in rows:
        if not isinstance(thread_id, str) or not thread_id:
            return False, {}, set()
        if account_id is not None and not isinstance(account_id, str):
            return False, {}, set()
        indexed.add(thread_id)
        if account_id and account_id.strip():
            owners[thread_id] = hashlib.sha256(account_id.encode("utf-8")).hexdigest()[:16]
    return True, owners, indexed


def read_owners(home=None) -> dict[str, str]:
    """Return thread_id -> CCC-compatible account hash from state_5.sqlite.

    Reads only thread IDs and creator_account_id via mode=ro. Missing, busy,
    malformed, or incomplete indexes fail closed as an empty mapping. Call from
    a background worker, not the UI event loop.
    """
    try:
        return read_confirmed_owners(home)
    except (OSError, TypeError, ValueError, RuntimeError):
        return {}


def read_confirmed_owners(home=None) -> dict[str, str]:
    """Distinguish an unavailable index from a verified empty one."""
    ok, owners, _ = _read_index(_codex_home(home))
    if not ok:
        raise OSError("Codex account index unavailable")
    return owners


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & flag)
    except (OSError, ValueError, RuntimeError):
        return True


def _validated_roots(home: Path):
    try:
        resolved_home = home.resolve(strict=True)
        if not resolved_home.is_dir() or _is_reparse(home):
            return resolved_home, []
        roots = []
        for name in ("sessions", "archived_sessions"):
            root = resolved_home / name
            if not root.exists():
                continue
            if _is_reparse(root):
                continue
            real = root.resolve(strict=True)
            if real.parent == resolved_home and real.is_dir():
                roots.append(real)
        return resolved_home, roots
    except (OSError, ValueError, RuntimeError):
        return None, []


def _file_is_safe(path: Path, root: Path) -> bool:
    try:
        current = path
        while current != root:
            if _is_reparse(current):
                return False
            current = current.parent
            if root not in current.parents and current != root:
                return False
        resolved = path.resolve(strict=True)
        return resolved.is_file() and resolved.is_relative_to(root)
    except (OSError, ValueError, RuntimeError):
        return False


def _thread_key(thread_id: str) -> str:
    return hashlib.sha256(thread_id.encode("utf-8")).hexdigest()[:20]


def _history(path):
    """Use CCC's validated complete-turn parser; never parse prompt/title text."""
    try:
        from .turn_usage import history
    except ImportError:
        # Supports offline tests run directly from stage46/ccc.
        from turn_usage import history
    return history(path, 0, include_recorded=True)


def _usage_rows(thread_id: str, batch) -> list[dict]:
    thread_key = _thread_key(thread_id)
    result = []
    for turn_id, values in batch.items():
        if not isinstance(turn_id, str) or not turn_id or not isinstance(values, dict):
            continue
        stamp = values.get("completed_at")
        model = values.get("model")
        if type(stamp) is not int or not 946684800 <= stamp < 4102444800:
            continue
        if not isinstance(model, str) or not model.strip() or len(model) > 200:
            continue
        counters = {out: values.get(source) for out, source in _TOKEN_FIELDS}
        if any(type(value) is not int or not 0 <= value < 2**63
               for value in counters.values()):
            continue
        duration = values.get("duration_ms")
        first = values.get("first_ms")
        if type(duration) is not int or not 0 <= duration < 2**63:
            duration = None
        if type(first) is not int or not 0 <= first <= (duration if duration is not None else 2**63 - 1):
            first = None
        turn_key = anonymous_turn_key(thread_id, turn_id)
        if turn_key is None:
            continue
        result.append({
            "turn": turn_key,
            "title": "本机未归属用量",
            "model": model,
            "ts": stamp,
            **counters,
            "thread_id": "anon-" + thread_key,
            "role": "本机未归属",
            "duration_ms": duration,
            "first_ms": first,
            "account_key": "",
            "usage_status": values.get("usage_status", "unknown"),
        })
    return result


class _Traversal:
    """Resumable bounded depth-first walk; only explicit session roots."""
    def __init__(self, roots):
        self.roots = roots
        self.root_index = 0
        self.stack = []
        self.pending = None
        self.cycle = 0

    def _push_root(self):
        while self.root_index < len(self.roots):
            root = self.roots[self.root_index]
            self.root_index += 1
            try:
                if not _is_reparse(root):
                    self.stack.append((root, os.scandir(root), 0))
                    return True
            except OSError:
                continue
        return False

    def next_entry(self):
        if self.pending is not None:
            entry, root, depth = self.pending
            self.pending = None
            return entry, root, depth, False
        while True:
            if not self.stack and not self._push_root():
                self.root_index = 0
                self.cycle += 1
                return None, None, 0, True
            directory, iterator, depth = self.stack[-1]
            try:
                entry = next(iterator)
            except StopIteration:
                iterator.close()
                self.stack.pop()
                continue
            except OSError:
                iterator.close()
                self.stack.pop()
                continue
            root = next((candidate for candidate in self.roots
                         if directory == candidate or candidate in directory.parents), None)
            if root is None:
                continue
            if entry.is_dir(follow_symlinks=False) and depth < _MAX_DEPTH:
                candidate = Path(entry.path)
                if not _is_reparse(candidate):
                    try:
                        self.stack.append((candidate, os.scandir(candidate), depth + 1))
                    except OSError:
                        pass
            return entry, root, depth, False

    def defer(self, entry, root, depth):
        self.pending = (entry, root, depth)

    def close(self):
        for _, iterator, _ in self.stack:
            try:
                iterator.close()
            except OSError:
                pass
        self.stack.clear()


def _snapshot(home_key, owners):
    owned_keys = {_thread_key(tid) for tid in owners}
    rows_by_turn = {}
    conflicts = set()
    for cache_key, cached in list(_CACHE.items()):
        if cached.get("home_key") != home_key:
            continue
        if cached["thread_key"] in owned_keys:
            _CACHE.pop(cache_key, None)
            continue
        for row in cached["rows"]:
            key = row["turn"]
            previous = rows_by_turn.get(key)
            if previous is None:
                rows_by_turn[key] = row
            elif previous != row:
                conflicts.add(key)
    for key in conflicts:
        rows_by_turn.pop(key, None)
    rows = list(rows_by_turn.values())
    rows.sort(key=lambda row: (row["ts"], row["turn"]), reverse=True)
    return rows


def _trim_cache():
    while len(_CACHE) > _MAX_CACHE_FILES:
        oldest = min(_CACHE, key=lambda key: _CACHE[key].get("seen_cycle", -1))
        _CACHE.pop(oldest, None)
    total = sum(len(item["rows"]) for item in _CACHE.values())
    while total > _MAX_CACHE_ROWS and _CACHE:
        oldest = min(_CACHE, key=lambda key: _CACHE[key].get("seen_cycle", -1))
        total -= len(_CACHE[oldest]["rows"])
        _CACHE.pop(oldest, None)


def read_extras(home=None) -> list[dict]:
    """Return bounded anonymous usage from ownerless/unindexed rollout files.

    Requires a complete successful index read. This function is intended to be
    invoked every few minutes by a background worker. Each call advances a
    resumable bounded walk and parses only changed, safe ordinary rollout files.
    No cache is written to disk and no session title/body/path is returned.
    """
    if not _LOCK.acquire(blocking=False):
        return []
    try:
        try:
            codex_home = _codex_home(home)
            ok, owners, indexed = _read_index(codex_home)
            if not ok:
                return []
            # Rollout filenames canonicalize UUIDs to lowercase; normalize the
            # successful index snapshot too, so case differences cannot expose
            # an owned thread as an anonymous extra.
            owners = {thread_id.lower(): key for thread_id, key in owners.items()}
            indexed = {thread_id.lower() for thread_id in indexed}
            canonical_home, roots = _validated_roots(codex_home)
            if canonical_home is None:
                return []
            home_key = str(canonical_home)
            now = time.monotonic()
            scanner = _SCANNERS.get(home_key)
            root_key = tuple(str(root) for root in roots)
            if scanner is None or scanner.root_key != root_key:
                if scanner is not None:
                    scanner.walk.close()
                    for key, value in list(_CACHE.items()):
                        if value.get("home_key") == home_key:
                            _CACHE.pop(key, None)
                scanner = _ScannerState(roots, root_key)
                _SCANNERS[home_key] = scanner
            if now - _LAST_RUN.get(home_key, 0.0) < _MIN_INTERVAL:
                return _snapshot(home_key, owners)
            _LAST_RUN[home_key] = now

            entries = files = byte_count = 0
            completed_cycle = False
            while entries < _MAX_ENTRIES_PER_CALL and files < _MAX_FILES_PER_CALL:
                entry, root, depth, cycle_done = scanner.walk.next_entry()
                if cycle_done:
                    completed_cycle = True
                    break
                entries += 1
                path = Path(entry.path)
                try:
                    if entry.is_dir(follow_symlinks=True) or _is_reparse(path):
                        continue
                    match = _VALID_THREAD.fullmatch(entry.name)
                    if not match:
                        continue
                    thread_id = match.group(1).lower()
                    if thread_id in owners:
                        continue
                    if thread_id in indexed or thread_id not in indexed:
                        pass  # both ownerless indexed and genuinely unindexed are eligible
                    if not _file_is_safe(path, root):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    size = info.st_size
                    mtime_ns = getattr(info, "st_mtime_ns", int(info.st_mtime * 1e9))
                    cache_key = hashlib.sha256(
                        os.fsencode(path.resolve(strict=False))
                    ).hexdigest()
                    cached = _CACHE.get(cache_key)
                    if cached and cached["size"] == size and cached["mtime_ns"] == mtime_ns:
                        cached["seen_cycle"] = scanner.walk.cycle
                        continue
                    if size > _MAX_FILE_BYTES:
                        _CACHE[cache_key] = {
                            "home_key": home_key, "size": size, "mtime_ns": mtime_ns,
                            "thread_key": _thread_key(thread_id),
                            "rows": [], "seen_cycle": scanner.walk.cycle,
                        }
                        continue
                    if byte_count + size > _MAX_BYTES_PER_CALL:
                        scanner.walk.defer(entry, root, depth)
                        break
                    files += 1
                    byte_count += size
                    try:
                        parsed = _usage_rows(thread_id, _history(path))
                    except (OSError, ValueError, RuntimeError, ImportError):
                        continue
                    _CACHE[cache_key] = {
                        "home_key": home_key, "size": size, "mtime_ns": mtime_ns,
                        "thread_key": _thread_key(thread_id),
                        "rows": parsed, "seen_cycle": scanner.walk.cycle,
                    }
                except (OSError, ValueError, RuntimeError):
                    continue

            if completed_cycle:
                # next_entry() increments cycle after the walk; entries seen in
                # the just-finished pass therefore carry cycle - 1.
                finished_cycle = scanner.walk.cycle - 1
                for cache_key, cached in list(_CACHE.items()):
                    if (cached.get("home_key") == home_key
                            and cached.get("seen_cycle", -1) < finished_cycle):
                        _CACHE.pop(cache_key, None)
            _trim_cache()
            return _snapshot(home_key, owners)
        except (OSError, sqlite3.Error, TypeError, ValueError, RuntimeError):
            return []
    finally:
        _LOCK.release()


class _ScannerState:
    def __init__(self, roots, root_key):
        self.walk = _Traversal(roots)
        self.root_key = root_key



