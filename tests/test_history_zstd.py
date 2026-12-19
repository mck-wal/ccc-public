import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

try:
    from compression import zstd
except ImportError:
    zstd = None

from ccc.backfill import Backfill
from ccc.detect import Watch
from ccc.store import Store
from ccc.turn_usage import history


BASE = 1_790_000_000


def _rollout(turn_id="turn-zstd", completed_at=BASE + 20):
    def event(payload):
        return json.dumps({"type": "event_msg", "payload": payload}, separators=(",", ":"))

    counters = lambda total: {
        "input_tokens": total - 10,
        "cached_input_tokens": 5,
        "output_tokens": 10,
        "reasoning_output_tokens": 2,
        "total_tokens": total,
    }
    rows = [
        event({"type": "token_count", "info": {"total_token_usage": counters(100)}}),
        event({"type": "task_started", "turn_id": turn_id}),
        event({"type": "token_count", "info": {"total_token_usage": counters(145)}}),
        event({"type": "task_complete", "turn_id": turn_id, "completed_at": completed_at}),
    ]
    return ("\n".join(rows) + "\n").encode()


@unittest.skipIf(zstd is None, "requires Python 3.14 compression.zstd")
class ZstdHistoryTests(unittest.TestCase):
    def test_history_streams_compressed_events_and_applies_since(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout-thread-a.jsonl.zst"
            path.write_bytes(zstd.compress(_rollout("turn-a")))

            rows = history(path, BASE + 10)
            filtered = history(path, BASE + 30)

        self.assertEqual(set(rows), {"turn-a"})
        self.assertEqual(rows["turn-a"]["total_tokens"], 45)
        self.assertEqual(filtered, {})

    def test_corrupt_or_truncated_compressed_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rollout-thread-a.jsonl.zst"
            path.write_bytes(zstd.compress(_rollout("turn-a"))[:-3])

            with self.assertRaises(OSError):
                history(path, BASE)

    def test_backfill_accepts_index_path_with_or_without_zst_suffix(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            (home / "archived_sessions").mkdir()
            plain_index = home / "sessions" / "rollout-thread-a.jsonl"
            compressed_index = home / "archived_sessions" / "rollout-thread-b.jsonl.zst"
            (home / "sessions" / "rollout-thread-a.jsonl.zst").write_bytes(
                zstd.compress(_rollout("turn-a"))
            )
            compressed_index.write_bytes(zstd.compress(_rollout("turn-b")))
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id, thread_source, updated_at_ms, rollout_path, model,
                    creator_account_id, updated_at, archived INTEGER DEFAULT 0
                )""")
                db.executemany("insert into threads values(?,?,?,?,?,?,?,?)", [
                    ("thread-a", "user", 1, str(plain_index), "gpt-test", "mine", BASE + 40, 0),
                    ("thread-b", "user", 1, str(compressed_index), "gpt-test", "mine", BASE + 40, 1),
                ])

            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(account="mine")
            backfill = Backfill()
            self.assertTrue(backfill.request("mine", BASE))
            while backfill.step(store, Watch(home), "mine"):
                pass

            rows = store.usage_rows()
            self.assertEqual({row["thread_id"] for row in rows}, {"thread-a", "thread-b"})
            self.assertEqual({row["total"] for row in rows}, {45})
            self.assertIn("新增 2 轮", backfill.status()[1])

            self.assertTrue(backfill.request("mine", BASE))
            while backfill.step(store, Watch(home), "mine"):
                pass
            self.assertEqual(len(store.usage_rows()), 2)

    def test_backfill_rejects_wrong_archive_root_and_mismatched_filename(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "sessions").mkdir()
            (home / "archived_sessions").mkdir()
            misplaced = home / "archived_sessions" / "rollout-thread-a.jsonl.zst"
            mismatch = home / "sessions" / "rollout-other-thread.jsonl.zst"
            misplaced.write_bytes(zstd.compress(_rollout("turn-a")))
            mismatch.write_bytes(zstd.compress(_rollout("turn-b")))
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id, thread_source, updated_at_ms, rollout_path, model,
                    creator_account_id, updated_at, archived INTEGER DEFAULT 0
                )""")
                db.executemany("insert into threads values(?,?,?,?,?,?,?,?)", [
                    ("thread-a", "user", 1, str(home / "archived_sessions" / "rollout-thread-a.jsonl"),
                     "gpt-test", "mine", BASE + 40, 0),
                    ("thread-b", "user", 1, str(mismatch), "gpt-test", "mine", BASE + 40, 0),
                ])

            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(account="mine")
            backfill = Backfill()
            self.assertTrue(backfill.request("mine", BASE))
            while backfill.step(store, Watch(home), "mine"):
                pass

            self.assertEqual(store.usage_rows(), [])
            self.assertIn("无法读取 2 个对话", backfill.status()[1])

    def test_backfill_skips_corrupt_file_and_reports_unreadable_count(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            sessions = home / "sessions"
            sessions.mkdir()
            path = sessions / "rollout-broken-thread.jsonl.zst"
            path.write_bytes(zstd.compress(_rollout("turn-broken"))[:-3])
            with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
                db.execute("""create table threads(
                    id, thread_source, updated_at_ms, rollout_path, model,
                    creator_account_id, updated_at, archived INTEGER DEFAULT 0
                )""")
                db.execute("insert into threads values(?,?,?,?,?,?,?,?)", (
                    "broken-thread", "user", 1, str(path), "gpt-test", "mine", BASE + 40, 0,
                ))

            store = Store(":memory:")
            self.addCleanup(store.close)
            store.set(account="mine")
            backfill = Backfill()
            self.assertTrue(backfill.request("mine", BASE))
            self.assertFalse(backfill.step(store, Watch(home), "mine"))

            self.assertEqual(store.usage_rows(), [])
            self.assertIn("无法读取 1 个对话", backfill.status()[1])


if __name__ == "__main__":
    unittest.main()
