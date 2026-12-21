"""Native Tk geometry and data-preservation tests for usage statistics."""
from datetime import date, timedelta
import tkinter as tk
from tkinter import ttk
import unittest
from unittest.mock import patch

from ccc.cards_ui import _CardsPage, ORANGE, BLUE, GREEN, TRACK
from ccc.token_display import compact


COMPOSITION = (
    ("non_cached", "非缓存输入", "3.12亿", ORANGE),
    ("cached", "缓存读取", "12.01亿", BLUE),
    ("output", "输出", "680.36万", GREEN),
)


class TokenCompositionLayoutTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"No graphics display: {error}")
        self.addCleanup(self.root.destroy)

    def build_page(self, scale, width, *, chart="composition"):
        self.root.tk.call("tk", "scaling", scale)
        self.set_width(width)
        page = _CardsPage(self.root, None)
        page._show_load_state("ready")
        page._open_tools("daily")
        target = page.composition_canvas if chart == "composition" else page.daily_canvas
        tab = target
        while not isinstance(tab.master, ttk.Notebook):
            tab = tab.master
        tab.master.select(tab)
        self.root.update()
        self.assertTrue(target.winfo_viewable(), "Geometry must use the chart visible to the user")
        page._update_summary([], [{"input": 1_513_000_000, "cached": 1_201_000_000,
                                  "output": 6_803_600, "total": 1_519_803_600}])
        self.root.update()
        return page

    def set_width(self, width):
        self.root.geometry(f"{width}x990")
        self.root.update()
        self.assertEqual(self.root.winfo_width(), width)

    def check_tile_labels(self, page):
        tiles = []
        for key, caption, count, color in COMPOSITION:
            with self.subTest(key=key):
                value = page.composition_values[key]
                tile = value.master
                titles = [widget for widget in tile.winfo_children() if widget.cget("text") == caption]
                title, = titles
                accent, = [widget for widget in tile.winfo_children() if widget.cget("text") == "●"]
                self.assertEqual(accent.cget("fg"), color)
                self.assertEqual(value.cget("text"), count)
                self.assertEqual(value.winfo_x(), title.winfo_x())
                self.assertGreaterEqual(value.winfo_y(), title.winfo_y() + title.winfo_height())
                self.assertGreaterEqual(value.winfo_width(), value.winfo_reqwidth())
                self.assertLessEqual(value.winfo_x() + value.winfo_width(), tile.winfo_width())
                tiles.append(tile)
        return tiles

    def test_wide_and_compact_width_keep_labels_bound_to_their_own_amounts(self):
        page = self.build_page(1.33, 1640)
        for width in (1640, 900, 1640):
            with self.subTest(width=width):
                self.set_width(width)
                tiles = self.check_tile_labels(page)
                self.assertTrue(all(tile.winfo_y() == tiles[0].winfo_y() for tile in tiles))
                for left, right in zip(tiles, tiles[1:]):
                    self.assertGreaterEqual(right.winfo_x() - (left.winfo_x() + left.winfo_width()), 7)
                stack = page.composition_canvas
                self.assertEqual([stack.itemcget(item, "fill") for item in stack.find_all()],
                                 [TRACK, ORANGE, BLUE, GREEN])

    def test_high_dpi_reflows_and_returns_to_three_columns(self):
        page = self.build_page(2.22, 900)
        wide = self.check_tile_labels(page)
        self.assertTrue(all(tile.winfo_y() == wide[0].winfo_y() for tile in wide))
        self.set_width(310)
        narrow = self.check_tile_labels(page)
        self.assertGreater(narrow[-1].winfo_y(), narrow[0].winfo_y(),
                           [(tile.winfo_width(), tile.master.winfo_width()) for tile in narrow])
        self.set_width(1640)
        restored = self.check_tile_labels(page)
        self.assertTrue(all(tile.winfo_y() == restored[0].winfo_y() for tile in restored))

    def test_exact_amount_remains_accessible_by_double_click(self):
        page = self.build_page(1.33, 900)
        widget = page.composition_values["cached"]
        with patch("ccc.cards_ui.messagebox.showinfo") as show:
            for stamp in (2000, 2030):
                widget.event_generate("<ButtonPress-1>", x=2, y=2, time=stamp)
                widget.event_generate("<ButtonRelease-1>", x=2, y=2, time=stamp+1)
            show.assert_called_once_with("精确 Token 数量", "缓存读取  1,201,000,000", parent=page.page)

    def test_fixed_daily_amounts_have_room_and_all_dates_remain_scrollable(self):
        page = self.build_page(2.22, 900, chart="daily")
        values = (13_040_900, 48_727_300, 42_997_200, 92_170_300, 66_682_600, 26_122_300)
        amounts = values * 5
        dates = [(date(2026,12,1) + timedelta(days=i)).isoformat() for i in range(len(amounts))]
        page.daily_series = [dict(day=day, total=amount, has_records=True, models={"demo": amount})
                             for day, amount in zip(dates, amounts)]
        for width in (900, 1640):
            with self.subTest(width=width):
                self.set_width(width)
                page._draw_daily()
                canvas = page.daily_canvas
                shown = canvas.find_withtag("daily-amount")
                self.assertEqual([canvas.itemcget(item, "text") for item in shown], list(map(compact, amounts)))
                self.assertEqual(len(canvas.find_withtag("daily-date")), len(dates))
                bounds = [canvas.bbox(item) for item in shown]
                self.assertGreaterEqual(min(right[0] - left[2] for left, right in zip(bounds, bounds[1:])), 12)
                self.assertAlmostEqual(canvas.xview()[1], 1, places=3)
                page._daily_xview("moveto", 0)
                self.assertAlmostEqual(canvas.xview()[0], 0, places=3)
                page._daily_jump_latest()
