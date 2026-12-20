"""Run the actual CCC navigation on a separate Windows desktop without switching desktops."""
import tempfile
import os
import unittest
from pathlib import Path

@unittest.skipUnless(os.name=="nt" and os.getenv("CCC_ISOLATED_UI")=="1",
                     "explicit isolated Windows run only")
class RadarWindows(unittest.TestCase):
    def test_navigation(self):
        from run_windows_isolated import assert_isolated
        assert_isolated(os.environ["CCC_TEST_DESKTOP"])
        root=store=None
        try:
            import tkinter as tk
            from ccc import ui
            from ccc.store import Store
            from ccc.reset_radar import ResetRadar
            from ccc.radar_ui import RadarPanel
            def descendants(master):
                for item in master.winfo_children():
                    yield item
                    yield from descendants(item)
            with tempfile.TemporaryDirectory(prefix="ccc-radar-ui-") as d:
                try:
                    store=Store(Path(d)/"isolated.sqlite3")
                    radar=ResetRadar(Path(d)/"isolated-radar.json",source=lambda:([],{}))
                    root=tk.Tk()
                    root.withdraw()
                    ui.build(root,store,lambda *_:None,lambda:False,lambda _:None,lambda:None,radar=radar)
                    button=next((x for x in descendants(root) if "text" in x.keys()
                                 and x.cget("text")=="重置雷达" and callable(getattr(x,"invoke",None))),None)
                    self.assertIsNotNone(button)
                    button.invoke()
                    root.update_idletasks()
                    panel=next(x for x in descendants(root) if isinstance(x,RadarPanel))
                    self.assertEqual("尚无排期",panel._labels["forecast"].cget("text"))
                    self.assertEqual(len(panel.cells),42)
                    self.assertIn("上个月",panel.month_buttons[0].cget("text"))
                    self.assertGreaterEqual(panel.month_buttons[0].winfo_reqwidth(),68)
                    self.assertGreaterEqual(panel.month_buttons[1].winfo_reqheight(),30)
                    outside=[w for w in panel.cells if str(w.cget("state"))=="disabled"]
                    self.assertTrue(outside)
                    self.assertTrue(all("/" in w.cget("text") for w in outside))
                    self.assertTrue(all(w.cget("bg")=="#0d1217" for w in outside))
                    self.assertIn("当前月份",panel.month_buttons[2].cget("text"))
                    today=panel.today
                    panel.render({"events":[{"date_label":today.isoformat(),"kind":"automatic",
                                             "status":"confirmed","source_name":"CodexRadar"}]})
                    self.assertIn("重置",panel.detail.cget("text"))
                    self.assertEqual(panel.spacing_value.cget("text"),"样本不足")
                    import time
                    now=time.time()
                    panel.render({"events":[dict(id=str(i),kind="automatic",status="confirmed",
                                        completed_at=now-i*86400) for i in (2,5,8)]})
                    self.assertEqual(panel.spacing_value.cget("text"),"约 3 天")
                    self.assertIn("2 段间隔",panel.spacing_context.cget("text"))
                    panel.render({"events":[{"date_label":today.isoformat(),"kind":"automatic",
                                             "status":"confirmed","source_name":"CodexRadar"}]})
                    self.assertEqual("normal",str(panel.link.cget("state")))
                    old_month=(panel.year,panel.month)
                    panel._move(-1)
                    self.assertNotEqual((panel.year,panel.month),old_month)
                    panel._home()
                    self.assertEqual(panel.selected,today)
                finally:
                    if root is not None:
                        root.destroy()
                    if store is not None:
                        store.close()
        finally:
            assert_isolated(os.environ["CCC_TEST_DESKTOP"])
