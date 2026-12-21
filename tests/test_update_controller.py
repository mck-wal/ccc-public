from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from ccc.store import Store
from ccc.update_controller import _update_blocker


class UpdateTaskSafetyTests(unittest.TestCase):
    now = 1800000000

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Store(Path(self.tmp.name) / "test.sqlite")
        self.addCleanup(self.db.close)
        self.engine = SimpleNamespace(pulse_in_flight=False)

    def test_idle_allows_update(self):
        with self.db.lock:
            self.assertEqual(_update_blocker(self.engine, self.db, self.now), "")

    def test_workers_and_opening_do_not_get_interrupted(self):
        for name, value in [("_job_workers", {"resume": object()}),
                            ("_submitting", {"resume"}), ("pulse_in_flight", True)]:
            with self.subTest(name=name):
                old = getattr(self.engine, name, None)
                setattr(self.engine,name,value)
                with self.db.lock:
                    self.assertIn("正在执行", _update_blocker(self.engine, self.db, self.now))
                setattr(self.engine,name,old)

    def test_due_wait_and_enabled_only(self):
        self.db.jobs = Mock(return_value=[{"state":"wait","kind":"new","due":self.now+5}])
        self.db.set(queue=True)
        with self.db.lock:
            self.assertIn("即将启动", _update_blocker(self.engine, self.db, self.now))
            self.db.set(queue=False)
            self.assertEqual(_update_blocker(self.engine, self.db, self.now), "")

    def test_opening_near_reset_or_quota_stale(self):
        self.db.set(timer=True, quota={"state":"active","five_reset":self.now+40},last_probe=self.now-1)
        with self.db.lock:
            self.assertIn("窗口", _update_blocker(self.engine, self.db, self.now))
            self.db.set(quota={"state":"active","five_reset":self.now+3600})
            self.assertEqual(_update_blocker(self.engine, self.db, self.now), "")
            self.db.set(last_probe=self.now-182)
            self.assertIn("窗口", _update_blocker(self.engine, self.db, self.now))
