import tempfile
import unittest
from pathlib import Path

from ccc.backup import snapshot
from ccc.restore import apply, preview
from ccc.store import Store


class RestoreTests(unittest.TestCase):
    def make_backup(self, root, account, add_jobs):
        source_path = root / "source.sqlite"
        source = Store(source_path)
        source.set(account=account)
        add_jobs(source)
        source.close()

        backup_path = root / "backup.sqlite"
        snapshot(source_path, backup_path)
        return backup_path

    @staticmethod
    def add_job(store, root, title="预约任务", parent_id=0, pattern=""):
        return store.add(
            title,
            "prompt",
            str(root),
            "gpt-6.2-sol",
            "high",
            due=0,
            priority=1,
            group="组",
            parent_id=parent_id,
            pattern=pattern,
        )

    def test_restore_pauses_jobs_and_repeated_apply_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.make_backup(
                root, "a", lambda db: self.add_job(db, root)
            )
            target = Store(root / "target.sqlite")
            try:
                target.set(account="a")
                rows, _ = preview(target, backup)
                self.assertEqual(apply(target, rows), 1)
                self.assertEqual(apply(target, rows), 0)
                jobs = target.jobs()
                self.assertEqual(len(jobs), 1)
                self.assertEqual(
                    jobs[0].get("status") or jobs[0].get("state"), "pause"
                )
            finally:
                target.close()

    def test_preview_rejects_different_source_and_target_accounts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.make_backup(
                root, "a", lambda db: self.add_job(db, root)
            )
            target = Store(root / "target.sqlite")
            try:
                target.set(account="b")
                with self.assertRaises(ValueError):
                    preview(target, backup)
            finally:
                target.close()

    def test_periodic_jobs_are_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.make_backup(
                root,
                "a",
                lambda db: self.add_job(db, root, pattern="daily"),
            )
            target = Store(root / "target.sqlite")
            try:
                target.set(account="a")
                rows, _ = preview(target, backup)
                self.assertEqual(rows, [])
            finally:
                target.close()

    def test_parent_and_child_jobs_are_both_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def add_parent_and_child(db):
                parent_id = self.add_job(db, root, title="父任务")
                self.add_job(db, root, title="子任务", parent_id=parent_id)

            backup = self.make_backup(root, "a", add_parent_and_child)
            target = Store(root / "target.sqlite")
            try:
                target.set(account="a")
                rows, _ = preview(target, backup)
                self.assertEqual(rows, [])
            finally:
                target.close()

    def test_apply_rejects_account_change_after_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            backup = self.make_backup(
                root, "a", lambda db: self.add_job(db, root)
            )
            target = Store(root / "target.sqlite")
            try:
                target.set(account="a")
                rows, _ = preview(target, backup)
                target.set(account="b")
                with self.assertRaises(ValueError):
                    apply(target, rows)
            finally:
                target.close()


if __name__ == "__main__":
    unittest.main()
