import unittest
from datetime import datetime

from ccc.usage_ui import _filter_date_bounds, usage_date_bounds


class UsageDateBoundsTests(unittest.TestCase):
    def test_presets_use_local_calendar_days_across_midnight(self):
        now = datetime(2026, 12, 15, 0, 5).timestamp()
        for label, start in (("今日", "2026-12-15"), ("近 7 天", "2026-12-09"),
                             ("近 30 天", "2026-11-16")):
            with self.subTest(label=label):
                since, until = usage_date_bounds(label, now=now)
                self.assertEqual(datetime.fromtimestamp(since).strftime("%Y-%m-%d"), start)
                self.assertEqual(datetime.fromtimestamp(until).strftime("%Y-%m-%d"), "2026-12-16")

    def test_cross_day_selection_has_inclusive_start_and_exclusive_end(self):
        since, until = usage_date_bounds("近 30 天", now=datetime(2026, 12, 15, 0, 5).timestamp())
        stamps = [
            datetime(2026, 11, 15, 23, 59, 59).timestamp(),
            since,
            datetime(2026, 12, 15, 23, 59, 59).timestamp(),
            until,
        ]
        selected = _filter_date_bounds([{"ts": ts} for ts in stamps], since, until)
        self.assertEqual([row["ts"] for row in selected], stamps[1:3])

    def test_custom_date_bounds_include_both_local_calendar_dates(self):
        since, until = usage_date_bounds(
            "自定义日期", start_date="2026-12-13", end_date="2026-12-14"
        )
        self.assertEqual(since, datetime(2026, 12, 13).timestamp())
        self.assertEqual(until, datetime(2026, 12, 15).timestamp())

    def test_all_history_has_no_bounds(self):
        self.assertEqual(usage_date_bounds("全部"), (0, None))


if __name__ == "__main__":
    unittest.main()
