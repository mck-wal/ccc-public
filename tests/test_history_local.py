import json
import sqlite3
from contextlib import closing

BASE=1_790_000_000
import tempfile
import unittest
from pathlib import Path

from ccc.backfill import Backfill
from ccc.detect import Watch
from ccc.store import Store


def usage(total):
    return dict(
        input_tokens=total - 10,
        output_tokens=10,
        total_tokens=total,
        cached_input_tokens=5,
        reasoning_output_tokens=2,
    )


def write_rollout(path, turns):
    path.parent.mkdir(parents=True, exist_ok=True)
    events = []
    for turn_id, completed_at, total in turns:
        for payload in (
            dict(type="task_started", turn_id=turn_id),
            dict(type="token_count", info=dict(total_token_usage=usage(total))),
            dict(type="task_complete", turn_id=turn_id, completed_at=BASE+completed_at),
        ):
            events.append(json.dumps(dict(type="event_msg", payload=payload)))
    path.write_text("\n".join(events)+"\n", encoding="utf-8")
    return str(path)


class LocalHistoryBackfill(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        (self.home / "sessions").mkdir()
        (self.home / "archived_sessions").mkdir()
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.set(account="mine")
        self.watch = Watch(self.home)
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db,db:
            db.execute(
                """create table threads(
                    id, thread_source, updated_at_ms, rollout_path, model,
                    creator_account_id, updated_at, archived INTEGER DEFAULT 0
                )"""
            )

    def add_thread(self, thread_id, kind, model, turns, account="mine", path=None, archived=0):
        if path is None:
            path = self.home / "sessions" / f"{thread_id}.jsonl"
        rollout_path = write_rollout(path, [(thread_id+"-"+k,at,n) for k,at,n in turns])
        with closing(sqlite3.connect(self.home / "state_5.sqlite")) as db,db:
            db.execute(
                """insert into threads(
                    id, thread_source, updated_at_ms, rollout_path, model,
                    creator_account_id, updated_at, archived
                ) values(?,?,?,?,?,?,?,?)""",
                (thread_id, kind, 1_200_000, rollout_path, model, account, BASE+1_200, archived),
            )

    def scan(self, backfill, since=1_000):
        self.assertTrue(backfill.request("mine", BASE+since))
        while backfill.step(self.store, self.watch, "mine"):
            pass

    def test_account_path_time_and_duplicate_isolation(self):
        turns = [("old", 900, 30), ("new", 1_100, 50)]
        self.add_thread("ordinary-null", None, "gpt-test", turns)
        self.add_thread("ordinary-user", "user", "gpt-test", turns)
        self.add_thread("work", "agent_created_thread", "chatgpt-web/gpt-test", turns)
        self.add_thread("subagent", "subagent", "gpt-test", turns)
        self.add_thread("other-account", "user", "gpt-test", turns, account="other")
        outside = self.home / "outside.jsonl"
        self.add_thread("escaped", "user", "gpt-test", turns, path=outside)

        backfill = Backfill()
        self.scan(backfill)
        rows = self.store.usage_rows()
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["turn"]==row["thread_id"]+"-new" and row["total"]==20 for row in rows))
        self.assertEqual(
            {row["thread_id"] for row in rows},
            {"ordinary-null", "ordinary-user", "work", "subagent"},
        )
        self.assertEqual(
            {row["role"] for row in rows},
            {"普通对话", "Web 工作对话", "原生子代理"},
        )

        self.scan(backfill)
        self.assertEqual(len(self.store.usage_rows()), 4)

    def test_cancel_stops_remaining_rows(self):
        turns = [("turn", 1_100, 50)]
        self.add_thread("first", "user", "gpt-test", turns)
        self.add_thread("second", "user", "gpt-test", turns)
        backfill = Backfill()
        self.assertTrue(backfill.request("mine", 1_000))
        self.assertTrue(backfill.step(self.store, self.watch, "mine"))
        self.assertEqual(len(self.store.usage_rows()), 1)

        backfill.cancel()
        self.assertFalse(backfill.step(self.store, self.watch, "mine"))
        self.assertFalse(backfill.status()[0])
        self.assertEqual(len(self.store.usage_rows()), 1)

    def test_owner_change_stops_remaining_rows(self):
        turns = [("turn", 1_100, 50)]
        self.add_thread("first", "user", "gpt-test", turns)
        self.add_thread("second", "user", "gpt-test", turns)
        backfill = Backfill()
        self.assertTrue(backfill.request("mine", 1_000))
        self.assertTrue(backfill.step(self.store, self.watch, "mine"))
        self.assertEqual(len(self.store.usage_rows()), 1)

        self.assertFalse(backfill.step(self.store, self.watch, "other"))
        active, message = backfill.status()
        self.assertFalse(active)
        self.assertIn("账户未确认或已变化", message)
        self.assertEqual(len(self.store.usage_rows()), 1)

    def test_archived_session_backfills_and_deduplicates(self):
        archive_path = self.home / "archived_sessions" / "archived-thread.jsonl"
        self.add_thread(
            "archived-thread",
            "user",
            "gpt-test",
            [("old", 900, 30), ("new", 1_100, 50)],
            path=archive_path,
            archived=1,
        )

        backfill = Backfill()
        self.scan(backfill)
        rows = self.store.usage_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["thread_id"], "archived-thread")
        self.assertEqual(rows[0]["turn"], "archived-thread-new")
        self.assertEqual(rows[0]["total"], 20)

        self.scan(backfill)
        self.assertEqual(len(self.store.usage_rows()), 1)

    def test_archived_session_rejects_unarchived_foreign_and_out_of_bounds(self):
        self.add_thread(
            "unarchived-misplaced",
            "user",
            "gpt-test",
            [("turn", 1_100, 50)],
            path=self.home / "archived_sessions" / "unarchived-misplaced.jsonl",
        )
        self.add_thread(
            "foreign-archive",
            "user",
            "gpt-test",
            [("turn", 1_100, 50)],
            account="other",
            path=self.home / "archived_sessions" / "foreign-archive.jsonl",
            archived=1,
        )
        self.add_thread(
            "../escaped-archive",
            "user",
            "gpt-test",
            [("turn", 1_100, 50)],
            path=self.home / "escaped-archive.jsonl",
            archived=1,
        )

        backfill = Backfill()
        self.scan(backfill)
        self.assertEqual(self.store.usage_rows(), [])


if __name__ == "__main__":
    unittest.main()
