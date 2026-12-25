import os
import unittest
from datetime import date, datetime
from types import SimpleNamespace

from ccc.radar_holidays import holiday_row
from ccc.radar_spacing import public_reset_spacing_90d
from ccc.radar_ui import BJ, RadarPanel, calendar_view, trusted_source


class TestHolidayEvidence(unittest.TestCase):
    def test_only_evidenced_dates_and_years(self):
        for day in (date(2024, 12, 25), date(2025, 1, 1), date(2026, 12, 24), date(2026, 12, 26)):
            self.assertIsNone(holiday_row(day))
        historical = holiday_row(date(2025, 12, 25))
        self.assertIn("历史先例", historical[1])
        self.assertIn("下午 04:01", historical[2]["detail"])
        self.assertIn("公布时间", historical[2]["detail"])
        for key in ("url", "secondary_url"):
            self.assertTrue(trusted_source(historical[2][key]))

    def test_this_year_not_promised(self):
        row = holiday_row(date(2026, 12, 25))
        self.assertEqual(("holiday", "圣诞节 · 观察"), row[:2])
        self.assertIn("不是今年的重置预告", row[2]["detail"])
        self.assertNotIn("probability", row[2])
        self.assertNotIn("official", row[2])

    def test_january_was_offer_end_not_a_new_reset(self):
        # January 1 was only the expiration of the temporary double allowance,
        # not a precedent for a separate or recurring reset.
        for year in (2026, 2027):
            self.assertIsNone(holiday_row(date(year, 1, 1)))
        self.assertIn("到 1 月 1 日", holiday_row(date(2025, 12, 25))[2]["detail"])

    def test_observation_never_enters_history_next_or_stats(self):
        day = date(2026, 12, 25)
        now = datetime(2026, 12, 25, 12, tzinfo=BJ).timestamp()
        today, events, latest, upcoming = calendar_view({}, now)
        self.assertEqual((day, {}, None, None), (today, events, latest, upcoming))
        self.assertEqual("holiday", RadarPanel._day_rows(SimpleNamespace(events=events), day)[0][0])
        self.assertFalse(events)
        self.assertEqual(0, public_reset_spacing_90d([], now).events)

    def test_confirmed_event_primary_on_shared_date_no_duplicates(self):
        day = date(2026, 12, 25)
        now = datetime(2026, 12, 26, 0, tzinfo=BJ).timestamp()
        view = {"events":[dict(kind="automatic", status="confirmed", date_label=day.isoformat())]}
        _, events, latest, nxt = calendar_view(view, now)
        root = SimpleNamespace(events=events)
        for _ in range(2):
            rows = RadarPanel._day_rows(root, day)
            self.assertEqual(["reset", "holiday"], [r[0] for r in rows])
        self.assertEqual((day, None, 1), (latest, nxt, len(events[day])))


@unittest.skipUnless(os.name == "nt" and os.getenv("CCC_ISOLATED_UI") == "1", "private Win32 desktop only")
class TestHolidayCalendarUI(unittest.TestCase):
    def test_select_day_view_source_in_real_panel(self):
        import tkinter as tk
        from run_windows_isolated import assert_isolated
        assert_isolated(os.environ["CCC_TEST_DESKTOP"])
        root = tk.Tk()
        try:
            root.geometry("1000x750")
            panel = RadarPanel(root)
            panel.pack(fill="both", expand=True)
            panel._pick(date(2026,12,25))
            root.update_idletasks()
            cell = next(c for c in panel.cells if c.cget("text").startswith("25\n"))
            self.assertIn("圣诞节", cell.cget("text"))
            cell.invoke()
            self.assertIn("观察", panel.detail.cget("text"))
            dialog = panel._show_day()
            def stream(w):
                yield w
                for child in w.winfo_children():
                    yield from stream(child)
            text = next(w for w in stream(dialog) if isinstance(w, tk.Text))
            body = text.get("1.0", "end")
            self.assertIn("查看 2025 年活动原文", body)
            self.assertIn("不是今年的重置预告", body)
            self.assertEqual("尚无排期", panel._labels["forecast"].cget("text"))
            self.assertEqual("暂无新预测", panel._labels["odds"].cget("text"))
            self.assertEqual("暂无记录", panel._labels["latest"].cget("text"))
            self.assertEqual("样本不足", panel.spacing_value.cget("text"))
            dialog.destroy()
        finally:
            root.destroy()
        assert_isolated(os.environ["CCC_TEST_DESKTOP"])
