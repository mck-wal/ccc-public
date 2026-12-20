"""Offline tests for account_index; all databases here are synthetic."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ccc import account_index
from ccc.account_index import read_owners


class ReadOwnersTests(unittest.TestCase):
    def make_state(self, home, *, schema=True, rows=()):
        home = Path(home)
        home.mkdir(parents=True, exist_ok=True)
        path = home / "state_5.sqlite"
        db = sqlite3.connect(path)
        try:
            if schema:
                db.execute(
                    "CREATE TABLE threads "
                    "(id TEXT PRIMARY KEY, creator_account_id TEXT, rollout_path TEXT)"
                )
                db.executemany(
                    "INSERT INTO threads(id, creator_account_id) VALUES (?, ?)", rows
                )
            db.commit()
        finally:
            db.close()
        return path

    def test_hashes_owner_and_ignores_missing_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            self.make_state(temp, rows=[
                ("thread-a", "account-a"), ("thread-b", "account-b"),
                ("thread-empty", ""), ("thread-null", None),
            ])
            result = read_owners(temp)
        self.assertEqual(result, {
            "thread-a": hashlib.sha256(b"account-a").hexdigest()[:16],
            "thread-b": hashlib.sha256(b"account-b").hexdigest()[:16],
        })

    def test_uses_codex_home_when_home_is_omitted(self):
        with tempfile.TemporaryDirectory() as temp:
            self.make_state(temp, rows=[("thread-a", "account-a")])
            with patch.dict("os.environ", {"CODEX_HOME": temp}):
                result = read_owners()
        self.assertEqual(set(result), {"thread-a"})

    def test_missing_or_incompatible_database_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(read_owners(temp), {})
            self.make_state(temp, schema=False)
            self.assertEqual(read_owners(temp), {})

    def test_database_remains_writable_after_read_only_lookup(self):
        with tempfile.TemporaryDirectory() as temp:
            path = self.make_state(temp, rows=[("thread-a", "account-a")])
            self.assertTrue(read_owners(temp))
            db = sqlite3.connect(path)
            try:
                db.execute("INSERT INTO threads(id, creator_account_id) VALUES (?, ?)",
                           ("thread-b", "account-b"))
            finally:
                db.close()



class ReadExtrasTests(unittest.TestCase):
    def setUp(self):
        account_index._CACHE.clear()
        account_index._SCANNERS.clear()
        account_index._LAST_RUN.clear()

    def make_state(self, home, rows):
        path = Path(home) / "state_5.sqlite"
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, creator_account_id TEXT)")
            db.executemany("INSERT INTO threads VALUES (?, ?)", rows)
            db.commit()
        finally:
            db.close()

    @staticmethod
    def rollout(thread_id, suffix=".jsonl"):
        return f"rollout-2026-09-01T00-00-00Z-{thread_id}{suffix}"

    def test_returns_only_anonymous_rows_from_ownerless_and_unindexed_files(self):
        ownerless = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        owned = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        unindexed = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            self.make_state(home, [(ownerless, None), (owned.upper(), "account-secret")])
            root = home / "sessions"
            root.mkdir()
            for tid in (ownerless, owned, unindexed):
                (root / self.rollout(tid)).write_text("synthetic", encoding="utf-8")
            batch = {"turn-secret": {
                "completed_at": 1798761600, "model": "test-model",
                "input_tokens": 10, "cached_input_tokens": 2, "output_tokens": 3,
                "reasoning_output_tokens": 1, "total_tokens": 13, "duration_ms": 20, "first_ms": 4,
            }}
            with patch.object(account_index, "_MIN_INTERVAL", 0), \
                 patch.object(account_index, "_history", return_value=batch) as history:
                rows = account_index.read_extras(home)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["account_key"] for r in rows}, {""})
        self.assertTrue(all(r["title"] == "本机未归属用量" for r in rows))
        self.assertTrue(all(r["role"] == "本机未归属" for r in rows))
        self.assertTrue(all(r["thread_id"].startswith("anon-") and
                            r["turn"].startswith("anon-") for r in rows))
        self.assertTrue(all("account-secret" not in repr(r) and
                            "turn-secret" not in repr(r) for r in rows))
        self.assertEqual(history.call_count, 2)
        self.assertTrue(all(len(key) == 64 and "thread_id" not in value
                            for key, value in account_index._CACHE.items()))

    def test_index_failure_never_scans_session_files(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home / "sessions").mkdir()
            with patch.object(account_index, "_history") as history:
                self.assertEqual(account_index.read_extras(home), [])
            history.assert_not_called()

    def test_emits_store_usage_row_fields_and_accepts_zst_candidate(self):
        tid = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            self.make_state(home, [])
            root = home / "archived_sessions"
            root.mkdir()
            (root / self.rollout(tid, ".jsonl.zst")).write_bytes(b"synthetic-zstd")
            batch = {"t": {"completed_at": 1798761600, "model": "m",
                            "input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 2,
                            "reasoning_output_tokens": 0, "total_tokens": 3}}
            with patch.object(account_index, "_MIN_INTERVAL", 0), \
                 patch.object(account_index, "_history", return_value=batch):
                rows = account_index.read_extras(home)
        self.assertEqual(len(rows), 1)
        self.assertEqual(set(rows[0]), {
            "turn", "title", "model", "ts", "input", "cached",
            "output", "reasoning", "total", "thread_id",
            "role", "duration_ms", "first_ms", "account_key", "usage_status",
        })

    def test_rollout_extras_count_in_the_daily_chart_once_and_stay_unassigned(self):
        from ccc.account_stats import combine_usage, select_usage
        from ccc.usage_charts import daily_model_usage, filter_rows, local_day, totals

        ownerless = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
        other = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        owned = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        repeated_turn = "same-turn-string"
        completed = 1797465600

        def metrics(total):
            return {
                "completed_at": completed, "model": "test-model",
                "input_tokens": total - 10, "cached_input_tokens": 50,
                "output_tokens": 10, "reasoning_output_tokens": 3,
                "total_tokens": total,
            }

        def rollout_bytes(total):
            values = metrics(total)
            completed_at = values.pop("completed_at")
            model = values.pop("model")
            events = [
                ("event_msg", {"type": "task_started", "turn_id": repeated_turn}),
                ("turn_context", {"turn_id": repeated_turn, "model": model}),
                ("event_msg", {"type": "token_count", "info": {"total_token_usage": values}}),
                ("event_msg", {"type": "task_complete", "turn_id": repeated_turn,
                               "completed_at": completed_at}),
            ]
            return "".join(json.dumps({"type": kind, "payload": payload}) + "\n"
                           for kind, payload in events).encode("utf-8")

        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            self.make_state(home, [(ownerless, None), (owned, "acct")])
            root = home / "sessions"
            root.mkdir()
            for tid in (ownerless, other, owned):
                (root / self.rollout(tid)).write_bytes(rollout_bytes(999 if tid == ownerless else 110))
            with patch.object(account_index, "_MIN_INTERVAL", 0):
                extras = account_index.read_extras(home)

            rows = [
                {"turn": repeated_turn, "thread_id": ownerless.upper(), "model": "test-model",
                 "ts": completed, "input": 80, "cached": 50, "output": 10,
                 "reasoning": 3, "total": 90},
                {"turn": "owned-turn", "thread_id": owned, "model": "test-model",
                 "ts": completed, "input": 110, "cached": 50, "output": 10,
                 "reasoning": 3, "total": 120},
            ]
            owners = account_index.read_owners(home)
            combined = combine_usage(rows, owners, extras)

        # The first extra matches exactly despite UUID casing. The other uses
        # an identical turn string but belongs to a different thread.
        self.assertEqual(len(extras), 2)
        self.assertEqual(len(combined), 3)
        self.assertEqual(totals(filter_rows(select_usage(combined, "")))["total"], 200)
        self.assertEqual(totals(filter_rows(select_usage(combined, owners[owned])))["total"], 120)
        daily = daily_model_usage(filter_rows(select_usage(combined, "*")))
        self.assertEqual(daily, [{"day": local_day(completed), "total": 320,
                                  "models": {"test-model": 320}}])

        # A corrupt/incomplete stored record must not block a valid local fallback.
        incomplete = dict(rows[0], total=None)
        repaired = filter_rows(combine_usage([incomplete], {}, extras))
        self.assertEqual(totals(repaired)["total"], 1109)
if __name__ == "__main__":
    unittest.main()



