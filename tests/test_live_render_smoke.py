"""End-to-end render regression using only isolated synthetic app data."""
from pathlib import Path
import os
from tempfile import TemporaryDirectory
from time import perf_counter, time
import tkinter as tk
import unittest
from unittest.mock import patch

from ccc import dashboard, ui
from ccc.store import Store
from tests.test_appointment_ui import walk
from tests.test_usage_page_load import pump


@unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI") == "1", "private desktop only")
class LiveRenderSmoke(unittest.TestCase):
    def test_fast_scroll_and_route_storm_leave_one_intact_visible_page(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "ui.sqlite")
            root = tk.Tk()
            try:
                now = int(time())
                with store.lock, store.db:
                    store.db.executemany(
                        "insert into samples(ts,five,week,five_reset,week_reset) values(?,?,?,?,?)",
                        [(now - i*300, (59-i)%100, 72, now+(i//60-1)*18000, now+86400)
                         for i in range(1600)],
                    )
                store.usage_rows = lambda since=0: [
                    {"turn":f"turn-{i}", "thread_id":f"test-session-{i//3}",
                     "ts":now-i*3600, "title":f"Test {i}", "model": "gpt-6.3-astra",
                     "input":1500+i, "cached":1000, "output":42, "total":1542+i,
                     "reasoning":9} for i in range(720) if now-i*3600>=since
                ]
                seen=[]
                class Capturing(dashboard.Navigation):
                    def __init__(self,*a,**kw):
                        super().__init__(*a,**kw)
                        seen.append(self)
                errors=[]
                root.report_callback_exception=lambda *ex:errors.append(ex)
                with patch.object(dashboard,"Navigation",Capturing):
                    ui.build(root, store, lambda *_:None, lambda:False, lambda *_:None, lambda *_:None)
                root.geometry("1360x850")
                root.update()
                nav=seen[0]
                home, usage, history=(next(p for p,title in nav.titles.items() if title==name)
                                      for name in ("概览","用量统计","额度历史"))
                for page in (history, home, usage):
                    nav.items[page].invoke()
                    root.update()
                    self.assertTrue(page.winfo_viewable())
                canvases=lambda: [w for w in walk(usage) if isinstance(w,tk.Canvas)
                            and hasattr(w,"_ccc_frame_viewport") and w.winfo_viewable()]
                pump(root,lambda: bool(canvases()))
                viewport=max(canvases(),key=lambda w:w.winfo_width()*w.winfo_height())
                def burst(count,delta):
                    for _ in range(count):
                        viewport.event_generate("<MouseWheel>",delta=delta)
                    root.update()
                    # Real scheduled paints and coalesced wheel flushes can settle.
                    pump(root,lambda: not getattr(viewport._ccc_frame_viewport,"_scroll_pending",None))
                    root.update()
                v0=viewport.yview()[0]
                burst(30,-120)
                pump(root,lambda: viewport.yview()[0]>v0)
                burst(60,120)
                pump(root,lambda: viewport.yview()[0]<.01)
                costs=[]
                for i in range(15):
                    last=(home,usage,history)[i%3]
                    t=perf_counter()
                    for page in (history,home,usage,last):
                        nav.items[page].invoke()
                    root.update()
                    costs.append((perf_counter()-t)*1000)
                    self.assertEqual([p for p in nav.items if p.winfo_ismapped()],[last])
                    self.assertEqual(nav.heading.cget("text"),nav.titles[last])
                    self.assertEqual(last.winfo_height(),nav.host.winfo_height())
                self.assertFalse(errors)
                print("15 rapid four-click batches, Tk callback+idle ms:",
                      "median",round(sorted(costs)[7],1),"max",round(max(costs),1))
            finally:
                for token in root.tk.call("after","info"):
                    root.after_cancel(token)
                root.destroy()
                store.close()
