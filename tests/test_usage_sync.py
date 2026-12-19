import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ccc.detect import Watch
from ccc.store import Store
from ccc.turn_usage import UsageCursor, _LIMIT, completed


BASE = 1_790_000_000


def _line(payload, kind="event_msg"):
    return json.dumps({"type": kind, "payload": payload}, separators=(",", ":")).encode() + b"\n"


def _count(total):
    return _line({"type": "token_count", "info": {"total_token_usage": {
        "input_tokens": total - 20,
        "cached_input_tokens": 5,
        "output_tokens": 20,
        "reasoning_output_tokens": 3,
        "total_tokens": total,
    }}})


def _start(turn):
    return _line({"type": "task_started", "turn_id": turn})


def _complete(turn, at=BASE + 10):
    return _line({"type": "task_complete", "turn_id": turn, "completed_at": at})


class UsageSyncTests(unittest.TestCase):
    def test_large_file_is_parsed_across_bounded_reads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "large.jsonl"
            padding = _line({"kind": "padding", "value": "x" * (3 * 1024 * 1024)}, "ignored")
            path.write_bytes(_count(100) + _start("split-turn") + padding + padding
                             + _count(150) + _complete("split-turn"))
            self.assertGreater(path.stat().st_size, _LIMIT)

            cursor = UsageCursor()
            first, caught_up = cursor.advance(path)
            self.assertFalse(caught_up)
            self.assertEqual(first, {})
            self.assertEqual(cursor.offset, _LIMIT)
            second, caught_up = cursor.advance(path)
            self.assertTrue(caught_up)
            self.assertEqual(second["split-turn"]["total_tokens"], 50)

    def test_watch_catches_up_large_session_over_multiple_ticks(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            padding = _line({"kind": "padding", "value": "x" * (3 * 1024 * 1024)}, "ignored")
            path = home / "sessions" / "rollout-large-thread.jsonl"
            path.write_bytes(_count(20) + _start("large-turn") + padding + padding
                             + _count(70) + _complete("large-turn"))
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id,thread_source,updated_at_ms,rollout_path,model,
                    creator_account_id,updated_at,archived
                )""")
                db.execute("insert into threads values(?,?,?,?,?,?,?,?)", (
                    "large-thread", "user", (BASE + 20) * 1000, str(path),
                    "gpt-test", "current-account", BASE + 20, 0,
                ))
            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(metrics_since=BASE, users_since=BASE, collect_users=1, measure_agents=1)
            watch = Watch(home)
            watch.agents(store, "current-account")
            self.assertEqual(store.usage_rows(), [])
            watch.agents(store, "current-account")
            self.assertEqual([row["total"] for row in store.usage_rows()], [50])
            watch.agents(store, "current-account")
            self.assertEqual([row["total"] for row in store.usage_rows()], [50])

    def test_tail_without_cumulative_baseline_never_counts_total_as_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tail.jsonl"
            oversized = _line({"kind": "padding", "value": "x" * (4 * 1024 * 1024 + 128)}, "ignored")
            path.write_bytes(_count(100) + oversized + _start("no-baseline")
                             + _count(240) + _complete("no-baseline"))
            self.assertNotIn("no-baseline", completed(path, BASE))

    def test_oversized_line_invalidates_active_turn_and_baseline(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "oversized.jsonl"
            oversized = _line({"kind": "padding", "value": "x" * (_LIMIT + 128)}, "ignored")
            path.write_bytes(_count(100) + _start("lost-baseline") + oversized
                             + _count(240) + _complete("lost-baseline"))
            cursor = UsageCursor()
            result = {}
            while True:
                batch, done = cursor.advance(path)
                result.update(batch)
                if done:
                    break
            self.assertNotIn("lost-baseline", result)

    def test_truncation_resets_incremental_state(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            path.write_bytes(b"z" * (5 * 1024 * 1024))
            cursor = UsageCursor()
            _, caught_up = cursor.advance(path)
            self.assertFalse(caught_up)

            path.write_bytes(_count(20) + _start("after-truncate") + _count(65)
                             + _complete("after-truncate"))
            batch, caught_up = cursor.advance(path)
            self.assertTrue(caught_up)
            self.assertEqual(batch["after-truncate"]["total_tokens"], 45)

    def test_file_replacement_resets_incremental_state(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            replacement = Path(folder) / "replacement.jsonl"
            path.write_bytes(_count(20) + _start("old") + _count(30) + _complete("old"))
            cursor = UsageCursor()
            first, caught_up = cursor.advance(path)
            self.assertTrue(caught_up)
            self.assertIn("old", first)

            replacement.write_bytes(_count(20) + _start("new") + _count(50) + _complete("new"))
            os.replace(replacement, path)
            second, caught_up = cursor.advance(path)
            self.assertTrue(caught_up)
            self.assertIn("new", second)

    def test_archived_path_is_resolved_and_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            archived = home / "archived_sessions"
            archived.mkdir()
            path = archived / "rollout-archived-id.jsonl"
            path.write_bytes(b"{}\n")
            watch = Watch(home)
            self.assertEqual(watch.session_file(path, "archived-id", archived=True), path.resolve())
            self.assertEqual(watch.session_file(path, "archived-id", archived=None), path.resolve())
            self.assertIsNone(watch.session_file(path, "archived-id"))

    def test_old_index_without_archived_column_finds_archived_rollout(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            (home / "archived_sessions").mkdir()
            path = home / "archived_sessions" / "rollout-legacy-archived.jsonl"
            path.write_bytes(_count(20) + _start("legacy-turn") + _count(75)
                             + _complete("legacy-turn"))
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id,thread_source,updated_at_ms,rollout_path,model,
                    creator_account_id,updated_at
                )""")
                db.execute("insert into threads values(?,?,?,?,?,?,?)", (
                    "legacy-archived", "user", (BASE + 20) * 1000, str(path),
                    "gpt-test", "current-account", BASE + 20,
                ))
            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(metrics_since=BASE, users_since=BASE, collect_users=1, measure_agents=1)
            watch = Watch(home)
            watch.agents(store, "current-account")
            rows = store.usage_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["thread_id"], "legacy-archived")
            self.assertEqual(rows[0]["total"], 55)
            self.assertEqual(watch.rollout("legacy-archived", "current-account"), path.resolve())

    def test_current_index_archive_flag_selects_archived_root(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            (home / "archived_sessions").mkdir()
            path = home / "archived_sessions" / "rollout-current-archived.jsonl"
            path.write_bytes(_count(20) + _start("current-turn") + _count(60)
                             + _complete("current-turn"))
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id,thread_source,updated_at_ms,rollout_path,model,
                    creator_account_id,updated_at,archived
                )""")
                db.execute("insert into threads values(?,?,?,?,?,?,?,?)", (
                    "current-archived", "user", (BASE + 20) * 1000, str(path),
                    "gpt-test", "current-account", BASE + 20, 1,
                ))
            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(metrics_since=BASE, users_since=BASE, collect_users=1, measure_agents=1)
            watch = Watch(home)
            watch.agents(store, "current-account")
            rows = store.usage_rows()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["thread_id"], "current-archived")
            self.assertEqual(rows[0]["total"], 40)
            self.assertEqual(watch.rollout("current-archived", "current-account"), path.resolve())


if __name__ == "__main__":
    unittest.main()
