import unittest

from ccc.help_text import HELP_TEXT, help_text


EXPECTED_KEYS = {
    "timer", "resume", "schedule", "network", "wrap", "wrap_settings",
    "pause", "timed_pause", "new", "batch", "five", "week",
    "refresh", "check", "usage", "tasks",
}


class HelpTextTests(unittest.TestCase):
    def test_all_keys_have_compact_title_and_plain_explanation(self):
        self.assertEqual(set(HELP_TEXT), EXPECTED_KEYS)
        for key, value in HELP_TEXT.items():
            with self.subTest(key=key):
                lines = value.splitlines()
                self.assertEqual(len(lines), 2)
                self.assertTrue(lines[0])
                self.assertTrue(lines[1])
                sentences = [s for s in lines[1].replace("！", "。").replace("？", "。").split("。") if s]
                self.assertGreaterEqual(len(sentences), 2)
                self.assertLessEqual(len(sentences), 3)
                self.assertNotRegex(value, r"回读|额度池|写入者|原轮次|探测|回执")

    def test_unknown_key_returns_empty_string(self):
        self.assertEqual(help_text("missing"), "")
        self.assertEqual(help_text(None), "")

    def test_text_distinguishes_quota_recovery_from_network_retry(self):
        self.assertIn("额度用完", help_text("resume"))
        self.assertIn("网络或服务中断", help_text("network"))
        self.assertIn("重试", help_text("network"))

    def test_reminder_line_uses_plain_setting_language(self):
        self.assertIn("提醒线", help_text("wrap"))
        self.assertIn("提醒线", help_text("wrap_settings"))


if __name__ == "__main__":
    unittest.main()
