import unittest
from unittest.mock import patch

from ccc.ui import _responsive_toolbar, _toolbar_rows


class FakeWidget:
    def __init__(self, width):
        self.width = width
        self.placed = None

    def winfo_reqwidth(self):
        return self.width

    def grid_forget(self):
        self.placed = None

    def grid(self, **kwargs):
        self.placed = kwargs

    def tkraise(self):
        self.raised = True

    def bind(self, *_args, **_kwargs):
        pass


class FakeContainer:
    def __init__(self, width):
        self.width = width
        self.column_weights = {}

    def winfo_exists(self):
        return True

    def winfo_width(self):
        return self.width

    def winfo_pixels(self, value):
        return int(value)

    def cget(self, option):
        return {"padx": 0, "borderwidth": 0, "highlightthickness": 0}[option]

    def bind(self, *_args, **_kwargs):
        pass

    def after_idle(self, callback):
        callback()

    def grid_columnconfigure(self, column, weight):
        self.column_weights[column] = weight

    def pack(self, **_kwargs):
        pass

    def pack_forget(self):
        pass


class ToolbarWrapTests(unittest.TestCase):
    def test_exact_fit_stays_on_one_row(self):
        self.assertEqual(_toolbar_rows([80, 100, 120], 300), ((0, 1, 2),))

    def test_narrow_width_wraps_without_losing_controls(self):
        rows = _toolbar_rows([90, 120, 70, 100], 220)
        self.assertEqual(tuple(i for row in rows for i in row), (0, 1, 2, 3))
        self.assertTrue(all(sum([90, 120, 70, 100][i] for i in row) <= 220 for row in rows))

    def test_125_to_150_percent_requests_remain_visible(self):
        base = [76, 112, 94, 83, 105]
        layouts = [_toolbar_rows([round(w * scale) for w in base], 400)
                   for scale in (1.25, 1.5)]
        for rows in layouts:
            self.assertEqual(tuple(i for row in rows for i in row), tuple(range(len(base))))
            self.assertGreater(len(rows), 1)

    def test_responsive_toolbar_uses_widget_request_widths_and_keeps_expand_entry(self):
        container = FakeContainer(230)
        widgets = [FakeWidget(width) for width in (45, 120, 80, 65)]
        controls = [(widgets[0], (0, 0), False), (widgets[1], (0, 0), True),
                    (widgets[2], (0, 0), False), (widgets[3], (0, 0), False)]
        with patch("ccc.ui.box", side_effect=lambda parent: FakeContainer(parent.width)):
            _responsive_toolbar(container, controls)
        self.assertTrue(all(widget.placed is not None for widget in widgets))
        self.assertTrue(all(widget.raised for widget in widgets))
        masters={widget.placed["in_"] for widget in widgets}
        self.assertGreater(len(masters), 1)
        for master in masters:
            placements=[widget.placed for widget in widgets if widget.placed["in_"] is master]
            self.assertEqual(min(f["column"] for f in placements),0)
        self.assertIn("e", widgets[1].placed["sticky"])


if __name__ == "__main__":
    unittest.main()
