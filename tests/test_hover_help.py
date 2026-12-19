import tkinter as tk
import unittest

from ccc.hover_help import HoverHelp, beside, help_badge


class HoverHelpTkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
            cls.root.withdraw()
            cls.root.update_idletasks()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Tk display unavailable: {exc}")

    @classmethod
    def tearDownClass(cls):
        try:
            cls.root.destroy()
        except tk.TclError:
            pass

    def setUp(self):
        self.frame = tk.Frame(self.root)
        self.child = tk.Label(self.frame, text="label")
        self.child.pack()
        self.frame.pack()
        self.root.update_idletasks()

    def tearDown(self):
        for widget in (self.frame,):
            try:
                widget.destroy()
            except tk.TclError:
                pass
        self.root.update_idletasks()

    def test_placement_prefers_anchor_and_stays_inside_right_monitor(self):
        self.assertEqual(beside((100,100,30,20),(0,0,800,600),(190,70)),(140,75))
        self.assertEqual(beside((740,4,30,20),(0,0,800,600),(190,70)),(540,0))
        self.assertEqual(beside((-50,4,30,20),(-800,0,0,600),(190,70)),(-250,0))

    def test_badge_is_nonmodal_and_unrelated_destroy_does_not_disable_it(self):
        b=help_badge(self.frame,"口径","这是一条悬停说明",delay_ms=35)
        b.pack()
        self.assertEqual(b.cget("command"),"")
        unrelated=tk.Label(self.root,text="temporary")
        unrelated.destroy()
        self.root.update_idletasks()
        h=b.ccc_help
        self.assertFalse(h._closed)
        h._on_enter()
        self.assertEqual(h._popup.state(),"withdrawn")
        self.root.after(80,self.root.quit)
        self.root.mainloop()
        self.assertEqual(h._popup.state(),"normal")
        self.assertIsNone(self.root.grab_current())
        self.assertEqual(h._popup_label.cget("text"),"这是一条悬停说明")
        h.dismiss()

    def test_real_popup_uses_lazy_text_and_dismisses(self):
        calls = []
        help_ui = HoverHelp(self.child, lambda: calls.append("resolved") or "帮助说明",
                            delay_ms=0, root=self.root)
        self.addCleanup(help_ui.close)
        help_ui._show()
        self.root.update_idletasks()
        self.assertEqual(calls, ["resolved"])
        self.assertEqual(help_ui._popup_label.cget("text"), "帮助说明")
        self.assertEqual(help_ui._popup.state(), "normal")
        help_ui.dismiss()
        self.assertEqual(help_ui._popup.state(), "withdrawn")

    def test_leave_cancels_pending_show_and_reenter_keeps_one_timer(self):
        help_ui = HoverHelp(self.child, "延迟说明", delay_ms=60, root=self.root)
        self.addCleanup(help_ui.close)
        help_ui._on_enter()
        first = help_ui._timer
        help_ui._on_leave()
        self.assertIsNone(help_ui._timer)
        help_ui._on_enter()
        self.assertNotEqual(help_ui._timer, first)
        self.root.after(100, self.root.quit)
        self.root.mainloop()
        self.assertEqual(help_ui._popup.state(), "normal")

    def test_descendant_enter_leave_and_global_click_cleanup(self):
        help_ui = HoverHelp(self.frame, "整块区域", delay_ms=0,
                            include_children=True, root=self.root)
        self.addCleanup(help_ui.close)
        self.assertIn(self.child, help_ui._targets)
        for sequence in ("<ButtonPress-1>", "<MouseWheel>"):
            help_ui._show()
            self.root.event_generate(sequence)
            self.root.update_idletasks()
            self.assertEqual(help_ui._popup.state(), "withdrawn", sequence)
        help_ui._show()
        help_ui._on_global_event()  # Escape uses the same dismissal callback.
        self.assertEqual(help_ui._popup.state(), "withdrawn")
        help_ui._on_enter()
        self.assertIsNotNone(help_ui._timer)
        help_ui.close()
        self.assertIsNone(help_ui._timer)
        self.assertTrue(help_ui._closed)

    def test_destroy_cleans_pending_callbacks_and_popup(self):
        help_ui = HoverHelp(self.frame, "生命周期", delay_ms=500, root=self.root)
        help_ui._on_enter()
        self.frame.destroy()
        self.root.update_idletasks()
        self.assertTrue(help_ui._closed)
        self.assertIsNone(help_ui._timer)


if __name__ == "__main__":
    unittest.main()
