import unittest

from ccc.window_change import describe


class WindowChangeTests(unittest.TestCase):
    def make_snapshot(self, **changes):
        snapshot = {
            "account": "account-1",
            "pool": "codex",
            "state": "active",
            "five_used": 80,
            "week_used": 40,
            "five_reset": 3600,
            "week_reset": 86400,
            "retry_at": 3600,
        }
        snapshot.update(changes)
        return snapshot

    def test_blocked_to_active_at_deadline_reports_normal_expiry(self):
        old = self.make_snapshot(state="blocked", retry_at=1000)
        new = self.make_snapshot(state="active", retry_at=1000)

        message = describe(old, new, 1000)

        self.assertIn("限制解除", message)
        self.assertIn("正常到期", message)

    def test_blocked_to_active_before_deadline_reports_early_recovery(self):
        old = self.make_snapshot(state="blocked", retry_at=1000)
        new = self.make_snapshot(state="active", retry_at=1000)

        message = describe(old, new, 700)

        self.assertIn("限制解除", message)
        self.assertIn("提前恢复", message)

    def test_usage_drop_and_reset_change_in_one_window_are_deduplicated(self):
        old = self.make_snapshot(five_used=80, five_reset=3600)
        new = self.make_snapshot(five_used=0, five_reset=7200)

        message = describe(old, new, 1000)

        self.assertIn("用量回落", message)
        self.assertEqual(message.count("五小时"), 1)
        self.assertNotIn("重置时刻变更", message)

    def test_idle_five_hour_reset_sliding_is_ignored(self):
        for new_state in ("idle", "active"):
            with self.subTest(new_state=new_state):
                old = self.make_snapshot(state="idle", five_reset=3600)
                new = self.make_snapshot(state=new_state, five_reset=7200)

                self.assertEqual("", describe(old, new, 1000))

    def test_active_new_five_hour_timer_is_reported(self):
        old = self.make_snapshot(state="active", five_reset=3600)
        new = self.make_snapshot(state="active", five_reset=7200)

        message = describe(old, new, 1000)

        self.assertIn("五小时", message)
        self.assertIn("重置时刻变更", message)

    def test_account_or_pool_change_is_not_compared(self):
        old = self.make_snapshot(state="blocked", retry_at=1000)
        for identity_change in (
            {"account": "account-2"},
            {"pool": "another-pool"},
        ):
            with self.subTest(identity_change=identity_change):
                new = self.make_snapshot(state="active", **identity_change)

                self.assertEqual("", describe(old, new, 1000))

    def test_unknown_state_does_not_turn_usage_drop_into_recovery(self):
        for old_state, new_state in (
            ("unknown", "active"),
            ("active", "unknown"),
            ("unknown", "unknown"),
        ):
            with self.subTest(old_state=old_state, new_state=new_state):
                old = self.make_snapshot(state=old_state, five_used=80)
                new = self.make_snapshot(state=new_state, five_used=0)

                self.assertEqual("", describe(old, new, 1000))


if __name__ == "__main__":
    unittest.main()