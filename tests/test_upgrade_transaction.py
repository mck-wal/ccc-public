import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from ccc.store import Store


class Upgrade(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"任务.sqlite3"
        with closing(Store(self.path)) as s:
            s.set(account="sample",timer=True,queue=False)
            jid=s.add("demo","preserve",tmp.name,"gpt-test","medium")
            s.change(jid,"wait",state="sending")
            with s.db:
                s.db.execute("drop table step_review")

    def test_once_before_reopening_and_preserves_inflight_copy(self):
        with closing(Store(self.path)) as s:
            self.assertEqual(s.jobs()[0]["state"],"check")
            copy=s.upgrade_copy
            self.assertTrue(copy.is_file())
        with closing(sqlite3.connect(copy)) as old:
            self.assertEqual(old.execute("select state,prompt from jobs").fetchone(),("sending","preserve"))
        with closing(Store(self.path)) as again:
            self.assertIsNone(again.upgrade_copy)
            self.assertTrue(again.get("timer"))
            self.assertFalse(again.get("queue"))

    def test_schema_and_recovery_rollback_together(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""create trigger test_failure before update of state on jobs
                begin select raise(abort,'simulate failed update');end""")
            db.commit()
        with self.assertRaises(sqlite3.DatabaseError):
            Store(self.path)
        self.check_original()

    def test_existing_backup_failure_stops_migration(self):
        with patch("ccc.backup.snapshot",side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                Store(self.path)
        self.check_original()

    def check_original(self):
        with closing(sqlite3.connect(self.path)) as db:
            self.assertFalse(db.execute("select 1 from sqlite_master where name='step_review'").fetchone())
            self.assertEqual(db.execute("select state from jobs").fetchone()[0],"sending")
            self.assertEqual(db.execute("pragma integrity_check").fetchone()[0],"ok")
