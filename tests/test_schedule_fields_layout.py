import tkinter as tk
import unittest
from tkinter import ttk

from ccc.deadline_ui import build as build_deadline
from ccc.schedule_fields import _schedule_hint_wraplength, build as build_schedule


class ScheduleLayoutTests(unittest.TestCase):
    def _window(self):
        root = tk.Tk()
        root.geometry("390x430")
        host = ttk.Frame(root)
        host.pack(fill="both", expand=True)
        return root, host

    def test_appointment_time_hint_wraps_below_entry_at_390_by_430(self):
        root, host = self._window()
        try:
            build_schedule(host)
            root.update_idletasks()
            root.update()
            form = host.winfo_children()[0]
            time_row = form.winfo_children()[0]
            time_row._schedule_reflow()
            entry = time_row._schedule_time_entry
            hint = time_row._schedule_time_hint
            self.assertEqual(hint.cget("text"), "本机时间，例如 2026-12-20 上午 08:00")
            self.assertGreater(int(hint.grid_info()["row"]), int(entry.grid_info()["row"]))
            self.assertGreater(time_row.winfo_width(), 300)
            self.assertEqual(int(hint.cget("wraplength")),
                             _schedule_hint_wraplength(time_row.winfo_width()))
            self.assertEqual(_schedule_hint_wraplength(390), 315)
        finally:
            root.destroy()

    def test_deadline_hint_uses_the_same_narrow_window_wrapping_pattern(self):
        root, host = self._window()
        try:
            build_deadline(host)
            root.update_idletasks()
            root.update()
            row = host.winfo_children()[0]
            hint = next(widget for widget in row.winfo_children()
                        if isinstance(widget, ttk.Label)
                        and widget.cget("text") == "本机时间，例如 2026-12-20 上午 08:00")
            entry = next(widget for widget in row.winfo_children()
                         if isinstance(widget, ttk.Entry))
            self.assertGreater(int(hint.grid_info()["row"]), int(entry.grid_info()["row"]))
            self.assertGreaterEqual(int(hint.cget("wraplength")), 160)
            self.assertEqual(int(hint.cget("wraplength")), 315)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
