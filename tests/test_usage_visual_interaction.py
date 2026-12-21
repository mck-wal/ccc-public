"""Use native Tk geometry and stable canvas object identities, not screenshot timing."""
import tkinter as tk
from tkinter import font
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from ccc.cards_ui import _CardsPage
from ccc.typography import TIME_INK


class UsageVisualInteraction(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.geometry("1050x770")
        self.page = _CardsPage(self.root, None)
        self.page._show_load_state("ready")
        self.page._open_tools("daily")
        self.root.update()
        self.assertTrue(self.page.daily_canvas.winfo_viewable())
        self.page.daily_series = [
            {"day": f"2026-12-{i:02d}", "models": {"model": 9001 * i}, "total": 9001 * i}
            for i in range(1, 30)]
        self.page._prepare_daily_series()
        self.page._draw_daily()
        self.root.update_idletasks()

    def test_motion_inside_one_day_keeps_one_overlay(self):
        page = self.page
        c = page.daily_canvas
        a, b, _ = page.daily_hitboxes[-2]
        x = int((a+b)/2-c.canvasx(0))
        page._daily_update_hover(x, 30)
        before = c.find_withtag("daily-tooltip")
        self.assertTrue(before)
        for y in range(30, 190):
            page._daily_update_hover(x, y)
        self.assertEqual(c.find_withtag("daily-tooltip"), before)
        page._daily_leave()
        self.assertFalse(c.find_withtag("daily-tooltip"))

    def test_position_only_configure_is_not_a_chart_resize(self):
        widget = Mock()
        callback = Mock()
        self.page._redraw_on_resize(widget, callback, width_only=True)
        handler = widget.bind.call_args.args[1]
        for y in range(100):
            handler(SimpleNamespace(x=0, y=y, width=712, height=80+y))
        self.assertEqual(callback.call_count, 1)
        handler(SimpleNamespace(x=0, y=0, width=650, height=80))
        self.assertEqual(callback.call_count, 2)

    def test_dates_and_daily_numbers_use_different_visible_roles(self):
        c = self.page.daily_canvas
        dates, amounts = c.find_withtag("daily-date"), c.find_withtag("daily-amount")
        self.assertEqual(len(dates), len(amounts))
        self.assertEqual(len(dates), 29)
        self.assertEqual(c.itemcget(dates[-1], "fill"), TIME_INK)
        amount = font.Font(root=c, font=c.itemcget(amounts[-1], "font"))
        date = font.Font(root=c, font=c.itemcget(dates[-1], "font"))
        self.assertEqual(amount.actual("weight"), "bold")
        self.assertEqual(date.actual("weight"), "normal")
        self.assertGreaterEqual(amount.actual("size"), 10)

    def test_latest_date_window_has_no_partly_visible_numbers(self):
        c = self.page.daily_canvas
        self.page._daily_jump_latest()
        left, right = c.canvasx(0), c.canvasx(c.winfo_width())
        for item in c.find_withtag("daily-amount") + c.find_withtag("daily-date"):
            x0, _, x1, _ = c.bbox(item)
            self.assertFalse(x0 < left < x1 or x0 < right < x1)

    def test_filter_controls_genuinely_stack_when_narrow(self):
        self.page._open_tools("report")
        self.root.geometry("680x770")
        self.root.update()
        top, bottom = self.page.filter_primary, self.page.filter_aux
        self.assertTrue(top.winfo_viewable() and bottom.winfo_viewable())
        self.assertGreaterEqual(bottom.winfo_y(), top.winfo_y() + top.winfo_height())


if __name__ == "__main__":
    unittest.main()
