"""Asynchronous, thread-safe cache loader for account attribution."""
import copy
import importlib
import re
import threading
import time

_HASH16 = re.compile(r"^[0-9a-fA-F]{16}$")


class AccountLoader:
    """Refresh account ownership before extras, without blocking callers.

    ``index`` and ``refresh_interval`` are optional seams for deterministic
    testing. Production defaults to the sibling ``account_index`` module and
    a 60-second successful-refresh cache.
    """

    def __init__(self, index=None, refresh_interval=60, *, remember_owners=None):
        self._index = index
        self._remember_owners = remember_owners
        self._refresh_interval = max(0.0, float(refresh_interval))
        self._lock = threading.RLock()
        self._owners = None
        self._extra_rows = []
        self._loading = False
        self._version = 0
        self._last_success = None
        self._closed = False
        self._worker = None

    def _get_index(self):
        if self._index is not None:
            return self._index
        package = __package__
        if package:
            return importlib.import_module(".account_index", package)
        return importlib.import_module("account_index")

    def request(self):
        """Start a refresh if stale; return immediately in every case."""
        with self._lock:
            if self._closed or self._loading:
                return
            if (self._last_success is not None and
                    time.monotonic() - self._last_success < self._refresh_interval):
                return
            self._loading = True
            self._worker = threading.Thread(
                target=self._refresh, name="CCC-account-loader", daemon=True
            )
            self._worker.start()

    @staticmethod
    def _clean_owners(owners):
        if not isinstance(owners, dict):
            raise TypeError("read_owners() must return a dict")
        clean = {}
        for thread_id, account_key in owners.items():
            if (not isinstance(thread_id, str) or not thread_id or
                    not isinstance(account_key, str) or
                    not _HASH16.fullmatch(account_key)):
                raise ValueError("read_owners() returned an invalid owner mapping")
            clean[thread_id] = account_key
        return clean

    @staticmethod
    def _clean_extras(rows):
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise TypeError("read_extras() must return a list of dict rows")
        return copy.deepcopy(rows)

    def _refresh(self):
        owners = extras = None
        owners_ok = extras_ok = False
        try:
            index = self._get_index()
            try:
                confirmed = getattr(index, "read_confirmed_owners", None)
                read_owners = confirmed if callable(confirmed) else index.read_owners
                owners = self._clean_owners(read_owners())
                owners_ok = True
            except Exception:
                pass
            if self._remember_owners is not None:
                try:
                    owners = self._clean_owners(self._remember_owners(owners if owners_ok else {}))
                except Exception:
                    # A failed local write must not obscure a valid native result.
                    pass
            try:
                extras = self._clean_extras(index.read_extras())
                extras_ok = True
            except Exception:
                pass
            if owners_ok and extras_ok:
                with self._lock:
                    if not self._closed:
                        self._owners = owners
                        self._extra_rows = extras
                        self._version += 1
                        self._last_success = time.monotonic()
            elif self._remember_owners is not None and owners is not None:
                # A missing Codex index is not proof that already verified
                # account ownership changed. Keep the saved ledger filterable
                # even at cold start, without guessing about anonymous extras.
                with self._lock:
                    if not self._closed:
                        self._owners = owners
                        if not owners_ok:
                            self._extra_rows = []
                        self._version += 1
                        self._last_success = time.monotonic()
        except Exception:
            # Keep the last complete snapshot if index lookup or either read fails.
            pass
        finally:
            with self._lock:
                self._loading = False

    def snapshot(self):
        """Return detached read-only-by-convention cache snapshots."""
        with self._lock:
            owners = None if self._owners is None else dict(self._owners)
            extras = [dict(row) for row in self._extra_rows]
            return owners, extras, self._loading, self._version

    def close(self):
        """Request shutdown without waiting for a possibly slow source read."""
        with self._lock:
            self._closed = True



