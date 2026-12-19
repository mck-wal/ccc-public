import unittest
from datetime import datetime

from ccc.deadline_ui import PRESETS, parse, resolve_deadline


class DeadlineUiTests(unittest.TestCase):
    def test_deadline_choices_are_explicit(self):
        self.assertEqual(PRESETS, ("不限", "预约后 30 分钟", "预约后 1 小时", "自定义时间"))

    def test_deadline_after_due_and_relative_options(self):
        self.assertEqual(resolve_deadline(PRESETS[1], "", 1000, 1500), 2800)
        self.assertEqual(resolve_deadline(PRESETS[2], "", 1000, 1500), 4600)
        self.assertEqual(resolve_deadline(PRESETS[0], "", None, 1500), 0)
        with self.assertRaisesRegex(ValueError, "必须晚于预约"):
            resolve_deadline(PRESETS[3], "2030-01-02 03:04", 2000000000, 1900000000)
        with self.assertRaisesRegex(ValueError, "先指定预约"):
            resolve_deadline(PRESETS[1], "", 0, 1500)

    def test_custom_deadline_parser(self):
        value = parse("2030-12-15 18:45")
        self.assertEqual((value.year, value.month, value.day, value.hour, value.minute),
                         (2030, 12, 15, 18, 45))
        with self.assertRaises(ValueError):
            parse("2030-02-30 18:45")


if __name__ == "__main__":
    unittest.main()
