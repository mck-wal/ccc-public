import tempfile
import unittest
from pathlib import Path

from ccc.store import Store


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "jobs.sqlite")
        self.store.set(account="a")
        self.job = self.store.add("private title", "private prompt", self.tmp.name, "gpt-test", "medium")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_wait_pause_cancel_and_latest_first(self):
        self.store.action(self.job, "pause")
        self.store.action(self.job, "cancel")
        items = self.store.timeline(self.job)
        self.assertEqual(items[0]["state"], "已取消")
        self.assertEqual(items[1]["state"], "已暂停")
        self.assertEqual(items[2]["state"], "等待")
        self.assertEqual(set(items[0]), {"ts", "state", "note"})

    def test_timeline_is_limited_to_latest_100(self):
        for n in range(105):
            self.store.change(self.job,"wait",note=str(n))
        self.assertEqual(len(self.store.timeline(self.job)), 100)
        self.assertEqual(self.store.timeline(self.job)[-1]["note"],"5")

    def test_timelines_are_isolated_by_job(self):
        other = self.store.add("other", "other prompt", self.tmp.name, "gpt-test", "medium")
        self.store.action(self.job, "pause")
        self.assertEqual(len(self.store.timeline(other)), 1)
        self.assertEqual(len(self.store.timeline(self.job)), 2)
        self.assertNotIn("private",repr(self.store.timeline(self.job)))

    def test_failed_state_change_does_not_add_history(self):
        before = self.store.timeline(self.job)
        with self.assertRaises((ValueError, KeyError)):
            self.store.change(self.job, "wait", state="invalid-state", note="bad")
        self.assertEqual(self.store.timeline(self.job), before)

    def test_reopen_marks_sending_for_verification_and_keeps_history(self):
        self.store.change(self.job, "wait", state="sending", note="准备提交")
        self.store.close()
        self.store = Store(Path(self.tmp.name) / "jobs.sqlite")
        items = self.store.timeline(self.job)
        self.assertEqual(items[0]["state"], "需核对")
        self.assertTrue(any(item["state"] == "等待" for item in items[1:]))


if __name__ == "__main__":
    unittest.main()
