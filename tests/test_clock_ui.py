import unittest
from datetime import datetime, timedelta, timezone
from ccc.clock_ui import format_dt,format_ts,parse_local_datetime,localize_dated_text
from ccc.schedule_fields import parse_local
from ccc.deadline_ui import parse as parse_deadline
from ccc.quota_chart import stamp
from ccc.radar_ui import stamp as radar_stamp

class ClockUiTests(unittest.TestCase):
    def test_noon_midnight_and_pm(self):
        for hour,text in ((0,"上午 12:05"),(3,"上午 03:05"),(12,"下午 12:05"),(19,"下午 07:05")):
            with self.subTest(hour=hour):
                date=datetime(2026,12,20,hour,5)
                self.assertEqual(format_dt(date,"%H:%M"),text)
                self.assertEqual(parse_local_datetime(format_dt(date)),date)
                self.assertEqual(parse_local(format_dt(date)),int(date.timestamp()))
                self.assertEqual(parse_deadline(format_dt(date)),date)
        self.assertEqual(parse_local_datetime("2026-12-20 19:05").hour,19)
        self.assertEqual(parse_local_datetime("2026-12-20 PM 12:05").hour,12)
        for text in ("2026-12-20 上午 00:05","2026-12-20 下午 13:05","2026-13-20 下午 12:05"):
            with self.assertRaises(ValueError): parse_local_datetime(text)

    def test_timezone_unchanged_and_no_mistaken_duration_conversion(self):
        zone=timezone(timedelta(hours=8))
        t=int(datetime(2026,12,20,8,0,tzinfo=zone).timestamp())
        self.assertEqual(format_ts(t,"%H:%M",tz=timezone.utc),"上午 12:00")
        self.assertEqual(radar_stamp(t),"2026-12-20 上午 08:00")
        self.assertEqual(radar_stamp(t,date_only=True),"2026-12-20")
        self.assertIn("下午",stamp(datetime(2026,12,20,19,5).timestamp()))
        self.assertEqual(localize_dated_text("2026-12-20 19:05:04，耗时 19:05:04"),
                         "2026-12-20 下午 07:05:04，耗时 19:05:04")
