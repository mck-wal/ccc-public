"""Interaction regression on mapped application controls, private desktop only."""
import os
import tempfile
import unittest
from pathlib import Path

@unittest.skipUnless(os.name=="nt" and os.getenv("CCC_ISOLATED_UI")=="1","isolated Windows only")
class AppHoverChecks(unittest.TestCase):
    def test_each_help_badge_maps_and_hides_without_a_new_window(self):
        import tkinter as tk
        from run_windows_isolated import assert_isolated
        from ccc import ui
        from ccc.reset_radar import ResetRadar
        from ccc.store import Store
        assert_isolated(os.environ["CCC_TEST_DESKTOP"])
        with tempfile.TemporaryDirectory(prefix="ccc-hover-ui-") as d:
            store=Store(Path(d)/"db.sqlite3")
            root=tk.Tk()
            try:
                radar=ResetRadar(Path(d)/"radar.json",source=lambda:([],{}))
                ui.build(root,store,lambda *_:None,lambda:False,lambda _v:None,lambda:None,radar=radar)
                root.geometry("1200x800")
                root.update()
                def all_widgets(w):
                    yield w
                    for i in w.winfo_children():
                        yield from all_widgets(i)
                tested=set()
                screens=(("用量统计",None,1),("用量统计","指标明细",3),("用量统计","交互图表",2),
                         ("重置雷达",None,1),("更多工具",None,1))
                for caption,tool,expected in screens:
                    nav=next(w for w in all_widgets(root) if getattr(w,"ccc_view_title",None)==caption)
                    nav.invoke()
                    root.update()
                    if tool:
                        button=next(w for w in all_widgets(root) if w.winfo_viewable()
                                    and isinstance(w,tk.ttk.Button) and str(w.cget("text"))==tool)
                        button.invoke();root.update()
                    hints=[w for w in all_widgets(root) if getattr(w,"ccc_help",None)
                           and w.winfo_viewable()]
                    self.assertEqual(len(hints),expected,(caption,tool))
                    for w in hints:
                        h=w.ccc_help
                        if h in tested:continue
                        self.assertTrue(w.winfo_viewable())
                        self.assertEqual(h._popup.state(),"withdrawn")
                        w.event_generate("<Enter>",when="now")
                        self.assertIsNotNone(h._timer)
                        root.after(h.delay_ms+75,root.quit)
                        root.mainloop()
                        root.update_idletasks()
                        self.assertTrue(h._popup.winfo_viewable(),str(w))
                        self.assertIs(h._popup.winfo_toplevel(),root)
                        self.assertTrue(h._popup_label.cget("text"))
                        self.assertIsNone(root.grab_current())
                        w.event_generate("<Leave>",when="now")
                        root.update_idletasks()
                        self.assertFalse(h._popup.winfo_ismapped())
                        tested.add(h)
                self.assertEqual(len(tested),6)
            finally:
                root.destroy()
                store.close()
                assert_isolated(os.environ["CCC_TEST_DESKTOP"])
