import unittest
from datetime import date
from ccc.radar_holidays import holiday_row
from ccc.radar_ui import calendar_view

class HolidayRelevance(unittest.TestCase):
    def test_no_new_year_only_christmas(self):
        for y in range(2026,2100):
            self.assertIsNone(holiday_row(date(y,1,1)))
            row=holiday_row(date(y,12,25))
            self.assertEqual(row[0],"holiday")
            self.assertIn("不是今年的重置预告",row[2]["detail"])
        self.assertIsNone(holiday_row(date(2024,12,25)))
        self.assertIn("确有重置",holiday_row(date(2025,12,25))[2]["title"])

    def test_actual_jan1_reset_remains(self):
        e={"id":"jan1-real","kind":"automatic","status":"confirmed","official":True,
           "date_label":"2026-01-01","title":"真实事件示例"}
        _, days, _, _=calendar_view({"events":[e]},now=1798231320)
        self.assertEqual(days[date(2026,1,1)][0][0],"reset")
        self.assertIsNone(holiday_row(date(2026,1,1)))
