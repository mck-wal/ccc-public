import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from ccc.backup import before_upgrade


def _create_legacy_database(path, *, populated=True, wal=False):
    db = sqlite3.connect(path)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, name TEXT);"
        "CREATE TABLE cfg (key TEXT PRIMARY KEY, value TEXT);"
    )
    if populated:
        db.execute("INSERT INTO jobs (name) VALUES ('legacy job')")
        db.execute("INSERT INTO cfg VALUES ('legacy', 'value')")
    db.commit()
    return db


class BeforeUpgradeTests(unittest.TestCase):
    def test_wal_committed_rows_are_in_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ccc.sqlite3"
            source = _create_legacy_database(path, wal=True)
            try:
                self.assertTrue(Path(str(path) + "-wal").exists())
                backup = before_upgrade(path)
                self.assertIsInstance(backup, Path)
                self.assertEqual(backup.parent, path.parent)
                with closing(sqlite3.connect(backup)) as saved:
                    self.assertEqual(saved.execute("SELECT name FROM jobs").fetchone(), ("legacy job",))
                    self.assertEqual(saved.execute("SELECT value FROM cfg").fetchone(), ("value",))
            finally:
                source.close()

    def test_existing_backup_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ccc.sqlite3"
            _create_legacy_database(path).close()
            occupied = path.with_name(path.name + ".before-v030.sqlite3")
            occupied.write_bytes(b"keep existing backup")
            backup = before_upgrade(path)
            self.assertNotEqual(backup, occupied)
            self.assertEqual(occupied.read_bytes(), b"keep existing backup")
            self.assertTrue(backup.is_file())

    def test_missing_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "new.sqlite3"
            self.assertIsNone(before_upgrade(path))
            self.assertFalse(path.exists())

    def test_memory_database_returns_none(self):
        self.assertIsNone(before_upgrade(":memory:"))

    def test_empty_legacy_database_is_not_backed_up(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "empty.sqlite3"
            _create_legacy_database(path, populated=False).close()
            self.assertIsNone(before_upgrade(path))
            self.assertEqual(list(Path(directory).glob("*.before-v030*.sqlite3")), [])

    def test_prepatch_full_database_is_backed_up_with_history_intact(self):
        from ccc.store import Store
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"ccc.sqlite3"
            db=Store(p)
            db.set(account="x")
            job=db.add("legacy","",directory,"gpt-test","high",thread_id="thread",turn_id="old")
            db.change(job,"wait",state="sending")
            db.change(job,"sending",state="check",note="原会话校验失败，正文未发送。")
            db.close()
            with closing(sqlite3.connect(p)) as old:
                old.execute("alter table jobs drop column submission")
                old.execute("alter table jobs drop column permission_fingerprint")
                old.commit()
            db=Store(p)
            try:
                self.assertIn("v048-resume",db.upgrade_copy.name)
                with closing(sqlite3.connect(db.upgrade_copy)) as snap:
                    self.assertNotIn("submission",{r[1] for r in snap.execute("pragma table_info(jobs)")})
                job=db.jobs()[0]
                self.assertEqual((job["state"],job["submission"],job["note"]),
                    ("check","legacy","原会话校验失败，正文未发送。"))
                self.assertFalse(db.action(job["id"],"wait"))
            finally:
                db.close()
