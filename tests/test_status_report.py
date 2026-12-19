import unittest

from ccc.store import Store
from ccc.status_report import render


class StatusReportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.set(account="account_secret", template="prompt_secret",
                       following={"thread_secret": 123},
                       quota=dict(state="active", five_used=15, week_used=10),
                       last_probe=1800000000)

    def test_report_hides_secrets_and_shows_remaining_quota(self):
        report = render(self.store, now=1800000010)
        self.assertIsInstance(report, str)
        self.assertTrue(any("\u4e00" <= c <= "\u9fff" for c in report))
        for secret in ("account_secret", "prompt_secret", "thread_secret"):
            self.assertNotIn(secret, report)
        self.assertIn("85%", report)
        self.assertIn("90%", report)

    def test_stale_probe_warning(self):
        self.assertIn("三分钟", render(self.store, now=1800000181))

    def test_paused_and_stopped_status(self):
        self.store.set(paused=True)
        self.assertIn("暂停", render(self.store, now=1800000010))
        self.store.report_status(stopped=True)
        self.assertIn("已退出",render(self.store,now=1800000010))
