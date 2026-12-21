import tkinter as tk
import unittest
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from ccc.cards_ui import (
    BLUE,
    TRACK,
    _CardsPage,
    _chart_model_labels,
    _daily_label_indices,
    _format_chart_count,
    _middle_ellipsis,
)


class _FixedFont:
    def measure(self, text):
        return len(text) * 8


class DailyChartLayoutTests(unittest.TestCase):
    def test_tooltip_count_has_compact_and_exact_forms(self):
        self.assertEqual(_format_chart_count(233_706_167), "2.34亿（233,706,167）")
        self.assertEqual(_format_chart_count(87_846_784), "8784.68万（87,846,784）")
        self.assertEqual(_format_chart_count(82_853), "8.29万（82,853）")
        self.assertEqual(_format_chart_count(8_784), "8,784")

    def test_date_labels_do_not_force_adjacent_last_date(self):
        labels = _daily_label_indices(16, 2)
        self.assertEqual(labels, (0, 2, 4, 6, 8, 10, 12, 15))
        self.assertEqual(_daily_label_indices(15, 2)[-1], 14)
        crowded = _daily_label_indices(30, 4)
        self.assertEqual((crowded[0], crowded[-1]), (0, 29))
        self.assertNotIn(28, crowded)

    def test_long_model_label_keeps_its_suffix(self):
        label = _middle_ellipsis("provider-model-family-long-suffix-v2", _FixedFont(), 112)
        self.assertIn("…", label)
        self.assertTrue(label.endswith("v2"))
        self.assertLessEqual(_FixedFont().measure(label), 112)


class DailyChartTkLayoutTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk is unavailable: {exc}")
        self.root.geometry("1460x973")
        self.page = _CardsPage(self.root, object())
        self.page._show_load_state("ready")
        self.page._open_tools("daily")
        self.page.daily_canvas.configure(height=260)
        self.root.update()  # deliver Windows Map/Configure for the selected interactive tab
        self.assertTrue(self.page.daily_canvas.winfo_viewable())

    def tearDown(self):
        if hasattr(self, "root"):
            try:
                self.root.destroy()
            except tk.TclError:
                pass

    def test_legend_reflows_and_ranking_keeps_seven_distinct_names_and_ids(self):
        models = ["6.3-astra", "6.2-sol", "6.1-sol-high", "6-sol",
                  "6-luna", "5.4-codex", "5.3-compact"]
        names = ["chatgpt-web/gpt-" + model for model in models]
        amounts = {name: (7 - i) * 33_000_000 for i, name in enumerate(names)}
        self.page.daily_series = [{"day": "2026-12-15", "models": amounts}]
        self.page._prepare_daily_series()
        self.page.model_data = [{"model": k, "total": v} for k, v in amounts.items()]
        legend, ranking = self.page.daily_legend, self.page.model_canvas
        for canvas in (legend, ranking):
            canvas.pack_forget()
        expected = ["Web · " + model for model in models]
        lines = []
        for width in (1214, 714, 1214):
            self.page.chart_book.select(0)
            legend.place(width=width)
            ranking.place(width=width)
            self.root.update_idletasks()
            self.assertEqual(legend.winfo_width(), width)
            items = legend.find_all()
            self.assertEqual(len(items), 7)
            lines.append(len({legend.coords(item)[1] for item in items}))
            for i, item in enumerate(items):
                self.assertEqual(legend.itemcget(item, "text"),
                                 f"● {expected[i]}  {amounts[names[i]] / sum(amounts.values()):.1%}")
                self.assertEqual(legend.itemcget(item, "fill"), self.page.daily_color_map[names[i]])
                x0, y0, x1, y1 = legend.bbox(item)
                self.assertGreaterEqual(min(x0, y0), 0)
                self.assertLessEqual(x1, width)
                self.assertLessEqual(y1, legend.winfo_height())
                if i:
                    last = legend.bbox(items[i - 1])
                    self.assertTrue(y0 >= last[3] or x0 >= last[2])
            self.page.chart_book.select(2)
            self.root.update_idletasks()
            texts = [item for item in ranking.find_all() if ranking.type(item) == "text"]
            self.assertEqual([ranking.itemcget(item, "text") for item in texts[::2]], expected)
            self.assertEqual([model for _, _, model in self.page.model_hitboxes], names)
            tracks = [i for i in ranking.find_all() if ranking.itemcget(i, "fill") == TRACK]
            self.assertEqual(len(tracks), 7)
            for i, track in enumerate(tracks):
                left, _, right, _ = ranking.coords(track)
                self.assertLess(ranking.bbox(texts[2 * i])[2], left)
                self.assertLess(left, right)
                self.assertLess(right, ranking.bbox(texts[2 * i + 1])[0])
        self.assertGreater(lines[1], lines[0])
        self.assertEqual(lines[0], lines[2])

    def test_short_names_distinguish_native_web_and_colliding_model_suffixes(self):
        names = ["gpt-6.2-sol", "chatgpt-web/gpt-6.2-sol",
                 "some-long-provider-model-1-long-suffix", "some-long-provider-model-2-long-suffix"]
        labels = _chart_model_labels(names, _FixedFont(), 128)
        self.assertEqual(labels[names[0]], "gpt-6.2-sol")
        self.assertEqual(labels[names[1]], "Web · 6.2-sol")
        self.assertEqual(len(set(labels.values())), len(names))
        self.assertTrue(all(_FixedFont().measure(label) <= 128 for label in labels.values()))

    def test_real_canvas_uses_tick_top_as_stack_denominator(self):
        self.page.daily_series = [
            {"day": f"2026-12-{day:02d}", "models": {"model": value}, "total": value}
            for day, value in ((11, 50_000_000), (12, 233_706_167), (13, 20_000_000))
        ]
        self.page.daily_color_map = {"model": BLUE}
        self.page._draw_daily()
        canvas = self.page.daily_canvas
        self.root.update_idletasks()

        grid_y = sorted(
            canvas.coords(item)[1]
            for item in canvas.find_withtag("all")
            if canvas.type(item) == "line" and canvas.itemcget(item, "fill") == TRACK
        )
        self.assertEqual(len(grid_y), 5)
        peak_items = canvas.find_withtag("daily-day-1")
        top = min(canvas.coords(item)[1] for item in peak_items)
        bottom = grid_y[-1]
        plot_height = bottom - grid_y[0]
        expected_top = bottom - plot_height * 233_706_167 / 400_000_000
        self.assertAlmostEqual(top, expected_top, delta=1.5)

    def test_daily_fixed_amounts_are_readable_with_no_hover(self):
        values = (9_999, 10_000, 234_567_891, 1_234_567_891_000)
        self.page.daily_series = [
            {"day": f"2026-12-{i + 1:02d}", "models": {"model": value}, "total": value}
            for i, value in enumerate(values)
        ]
        self.page.daily_color_map = {"model": BLUE}
        canvas = self.page.daily_canvas
        self.page._draw_daily()
        numbers = canvas.find_withtag("daily-amount")
        self.assertEqual([canvas.itemcget(item, "text") for item in numbers],
                         ["9,999", "1万", "2.35亿", "1.23万亿"])
        self.assertEqual([canvas.itemcget(item, "text") for item in canvas.find_withtag("daily-date")],
                         ["12-01", "12-02", "12-03", "12-04"])
        for first, second in zip(numbers, numbers[1:]):
            self.assertLessEqual(canvas.bbox(first)[2], canvas.bbox(second)[0])
        self.assertFalse(canvas.find_withtag("daily-tooltip"))

    def test_hover_hitboxes_stay_disjoint_after_horizontal_scroll(self):
        self.page.daily_series = [
            {"day": (date(2026, 1, 1) + timedelta(days=index)).isoformat(),
             "models": {"model": 1000 + index}, "total": 1000 + index}
            for index in range(240)
        ]
        self.page.daily_color_map = {"model": BLUE}
        self.page._draw_daily()
        boxes = self.page.daily_hitboxes
        for previous, current in zip(boxes, boxes[1:]):
            self.assertLessEqual(previous[1], current[0])

        canvas = self.page.daily_canvas
        canvas.xview_moveto(0.55)
        selected = boxes[180][2]
        pointer_x = (boxes[180][0] + boxes[180][1]) / 2 - canvas.canvasx(0)
        self.page._daily_update_hover(pointer_x, 80)
        self.assertEqual(self.page._daily_hover_day, selected["day"])
        tooltip = canvas.bbox("daily-tooltip")
        self.assertIsNotNone(tooltip)
        self.assertGreaterEqual(tooltip[0], canvas.canvasx(0))
        self.assertLessEqual(tooltip[2], canvas.canvasx(canvas.winfo_width()))
        selected_items = canvas.find_withtag("daily-day-180")
        bar_left = min(canvas.coords(item)[0] for item in selected_items)
        bar_right = max(canvas.coords(item)[2] for item in selected_items)
        self.assertTrue(tooltip[2] <= bar_left or tooltip[0] >= bar_right)

        next_pointer_x = (boxes[181][0] + boxes[181][1]) / 2 - canvas.canvasx(0)
        self.page._daily_update_hover(next_pointer_x, 80)
        self.assertEqual(self.page._daily_hover_day, boxes[181][2]["day"])
        old_item = self.page.daily_bar_items[boxes[180][2]["day"]][0][0]
        new_item = self.page.daily_bar_items[boxes[181][2]["day"]][0][0]
        self.assertEqual(canvas.itemcget(old_item, "fill"), self.page.daily_bar_items[boxes[180][2]["day"]][0][2])
        self.assertEqual(canvas.itemcget(new_item, "fill"), BLUE)
        self.page._daily_leave()
        self.assertEqual(canvas.itemcget(old_item, "fill"), BLUE)
        self.assertFalse(canvas.find_withtag("daily-tooltip"))

    def test_date_presets_open_latest_and_explicit_jump_preserves_fixed_axis(self):
        self.root.geometry("840x720")
        self.page._open_tools("filters")
        self.root.update_idletasks()
        today = date.today()
        self.page.rows = [
            {"turn": f"t-{i}", "thread_id": "test", "title": "fixture",
             "model": "model", "role": "普通对话", "ts": datetime.combine(
                 today - timedelta(days=i), datetime.min.time()).timestamp() + 3600,
             "input": 10_000_001, "cached": 1, "output": 16, "total": 10_000_017}
            for i in range(90)
        ]
        self.page.render()
        self.root.update_idletasks()
        canvas, axis = self.page.daily_canvas, self.page.daily_axis
        for preset, amount in (("近 30 天", 30), ("近 90 天", 90), ("近 30 天", 30)):
            start, end, _ = next(entry for entry in self.page.range_hitboxes if entry[2] == preset)
            self.page._range_clicked(SimpleNamespace(x=(start + end) / 2))
            self.root.update_idletasks()
            self.assertEqual(len(self.page.daily_hitboxes), amount)
            self.assertEqual(self.page.daily_hitboxes[-1][2]["day"], today.isoformat())
            self.assertGreater(canvas.xview()[0], 0)
            self.assertAlmostEqual(canvas.xview()[1], 1.0)
            last_label = canvas.find_withtag("daily-date")[-1]
            self.assertLessEqual(canvas.bbox(last_label)[2], canvas.canvasx(canvas.winfo_width()))
            ticks = [(axis.coords(item), axis.itemcget(item, "text"))
                     for item in axis.find_withtag("daily-axis")]
            self.assertEqual(len(ticks), 5)
            self.page._daily_xview("moveto", "0")
            self.root.update_idletasks()
            self.assertEqual(canvas.xview()[0], 0)
            self.assertEqual(ticks, [(axis.coords(item), axis.itemcget(item, "text"))
                                     for item in axis.find_withtag("daily-axis")])
            self.assertFalse(self.page.daily_latest_button.instate(("disabled",)))
        self.page.daily_latest_button.invoke()
        self.root.update_idletasks()
        self.assertAlmostEqual(canvas.xview()[1], 1.0)
        self.assertTrue(self.page.daily_latest_button.instate(("disabled",)))

    def test_manual_history_tracks_same_day_when_dates_or_plot_width_change(self):
        today = date.today()
        def rows(first, count, amount):
            return [{"day": (today + timedelta(days=i)).isoformat(),
                     "models": {"model": amount}, "total": amount}
                    for i in range(first, first + count)]
        self.page.daily_series = rows(-89, 90, 5000)
        self.page.daily_color_map = {"model": BLUE}
        self.page._draw_daily()
        self.root.update_idletasks()
        self.page._daily_xview("moveto", "0.28")
        day, offset = self.page._daily_visible_anchor()
        self.assertFalse(self.page._daily_follow_latest)
        self.page.daily_series = rows(-98, 101, 750_000_000)
        self.page._draw_daily()
        self.root.update_idletasks()
        self.assertEqual(self.page._daily_visible_anchor()[0], day)
        self.assertAlmostEqual(self.page._daily_visible_anchor()[1], offset, delta=0.06)
        self.root.geometry("950x720")
        self.root.update_idletasks()
        self.assertEqual(self.page._daily_visible_anchor()[0], day)
        self.page._daily_jump_latest()
        self.page.daily_series = rows(-98, 103, 1_235_000_000_000)
        self.page._draw_daily()
        self.root.update_idletasks()
        self.assertAlmostEqual(self.page.daily_canvas.xview()[1], 1.0)
        self.assertEqual(self.page.daily_hitboxes[-1][2]["day"],
                         (today + timedelta(days=4)).isoformat())

    def test_tooltip_expands_for_distinct_model_names_and_keeps_exact_counts(self):
        self.page.daily_series = [{
            "day": "2026-12-15",
            "models": {
                "chatgpt-web/gpt-6.2-sol": 87_846_784,
                "chatgpt-web/gpt-6-luna": 82_853,
            },
            "total": 87_929_637,
            "interrupted_turns": 3, "interrupted_tokens": 14_036_821,
        }]
        self.page.daily_color_map = {
            "chatgpt-web/gpt-6.2-sol": BLUE,
            "chatgpt-web/gpt-6-luna": "#a36bd8",
        }
        self.page._draw_daily()
        canvas = self.page.daily_canvas
        self.root.update_idletasks()
        selected = self.page.daily_hitboxes[0][2]
        self.page._daily_update_hover(120, 80)

        box = canvas.bbox("daily-tooltip")
        self.assertIsNotNone(box)
        self.assertLessEqual(box[2] - box[0], 470)
        self.assertGreaterEqual(
            box[2] - box[0], min(400, canvas.winfo_width() - 12)
        )
        texts = [canvas.itemcget(item, "text") for item in canvas.find_withtag("daily-tooltip")
                 if canvas.type(item) == "text"]
        self.assertIn("chatgpt-web/gpt-6.2-sol", texts)
        self.assertIn("chatgpt-web/gpt-6-luna", texts)
        self.assertTrue(any("87,846,784" in value for value in texts))
        self.assertTrue(any("82,853" in value for value in texts))
        self.assertTrue(any("失败／中断 3 轮" in value and "14,036,821" in value for value in texts))
        self.assertEqual(len({self.page.daily_color_map[name] for name in selected["models"]}), 2)


if __name__ == "__main__":
    unittest.main()
