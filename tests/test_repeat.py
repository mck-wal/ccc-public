import unittest
from datetime import datetime

from ccc.repeat import next_time


def local_time(day, hour=9, minute=30, second=0):
    return int(datetime(2026, 12, day, hour, minute, second).timestamp())


class RepeatTests(unittest.TestCase):
    def test_daily_strictly_after_first_and_after(self):
        first = local_time(7)
        cases = [
            (local_time(6), local_time(8)),
            (first, local_time(8)),
            (local_time(8, 9, 29, 59), local_time(8)),
            (local_time(8), local_time(9)),
            (local_time(15, 18), local_time(16)),
        ]
        for after, expected in cases:
            with self.subTest(after=after):
                actual = next_time(first, "daily", after)
                self.assertEqual(actual, expected)
                self.assertGreater(actual, max(first, after))

    def test_weekdays_skip_weekends_and_missed_days(self):
        first = local_time(11)  # Friday
        cases = [
            (first, local_time(14)),
            (local_time(12), local_time(14)),
            (local_time(13, 23), local_time(14)),
            (local_time(14), local_time(15)),
            (local_time(19), local_time(21)),
        ]
        for after, expected in cases:
            with self.subTest(after=after):
                self.assertEqual(next_time(first, "weekdays", after), expected)

    def test_weekdays_with_weekend_first(self):
        first = local_time(12)  # Saturday
        self.assertEqual(next_time(first, "weekdays", local_time(11)), local_time(14))

    def test_weekly_preserves_weekday_and_time(self):
        first = local_time(7)  # Monday
        cases = [
            (local_time(6), local_time(14)),
            (first, local_time(14)),
            (local_time(14, 9, 29, 59), local_time(14)),
            (local_time(14), local_time(21)),
            (local_time(23), local_time(28)),
        ]
        for after, expected in cases:
            with self.subTest(after=after):
                self.assertEqual(next_time(first, "weekly", after), expected)

    def test_unknown_pattern_raises_value_error(self):
        for pattern in ("", "monthly", "unknown"):
            with self.subTest(pattern=pattern):
                with self.assertRaises(ValueError):
                    next_time(local_time(7), pattern, local_time(8))


if __name__ == "__main__":
    unittest.main()
