"""Regression counters for hot interaction paths; no live Codex or account used."""
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import patch
from time import perf_counter

from ccc.dashboard import Navigation
from ccc.hover_help import HoverHelp
from ccc.scroll_viewport import FrameViewport


class RenderWork(TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("900x600")
        self.addCleanup(self.root.destroy)

    def test_unrelated_layout_does_not_fan_out_to_dormant_hints(self):
        with patch.object(HoverHelp, "_on_root_event", autospec=True) as notify:
            targets = [tk.Label(self.root, text="help") for _ in range(24)]
            for t in targets:
                HoverHelp(t, "Details", root=self.root)
            self.root.update()
            other = tk.Frame(self.root)
            other.pack()
            self.root.update()
            notify.reset_mock()
            start = perf_counter()
            for n in range(120):
                other.event_generate("<Configure>", width=400 + n, height=280)
            ms = (perf_counter() - start) * 1000
            print("BENCH: 120 unrelated Configure x 24 inactive hints:", notify.call_count, "callbacks;", round(ms, 2), "ms")
            self.assertEqual(notify.call_count, 0)

    def test_wheel_burst_preserves_distance_and_coalesces_native_moves(self):
        host = ttk.Frame(self.root)
        host.pack(fill="both", expand=True)
        host.rowconfigure(0,weight=1)
        host.columnconfigure(0,weight=1)
        canvas = tk.Canvas(host, bd=0, highlightthickness=0)
        canvas.grid(sticky="nsew")
        bar = ttk.Scrollbar(host,command=canvas.yview)
        body = tk.Frame(canvas, height=13000, width=500)
        port = FrameViewport(canvas, body, bar)
        self.root.update()
        with patch.object(canvas, "yview_moveto", wraps=canvas.yview_moveto) as moves, patch.object(port, "refresh", wraps=port.refresh) as refresh:
            start=perf_counter()
            for _ in range(240):
                port.scroll_units(1)
            self.root.update()
            duration=(perf_counter()-start)*1000
            print("BENCH: 240 wheel steps:", moves.call_count, "native moves;", refresh.call_count, "reflows;", round(duration,2), "ms")
            self.assertAlmostEqual(canvas.canvasy(0), 240*16,delta=1)
            self.assertEqual(moves.call_count, 1)
            self.assertLessEqual(refresh.call_count, 1)

    def test_precision_wheel_keeps_subpixel_distance_across_frames(self):
        from types import SimpleNamespace
        host = ttk.Frame(self.root)
        host.pack(fill="both", expand=True)
        host.columnconfigure(0, weight=1)
        host.rowconfigure(0, weight=1)
        canvas = tk.Canvas(host, bd=0, highlightthickness=0)
        canvas.grid(sticky="nsew")
        port = FrameViewport(canvas, tk.Frame(canvas, height=13000), ttk.Scrollbar(host))
        self.root.update()
        for _ in range(30):
            port.scroll_wheel(SimpleNamespace(delta=-1))
            self.root.update_idletasks()
        self.assertAlmostEqual(canvas.canvasy(0), 12, delta=1)
        # Two gestures can land in the same draw; the reversal starts at the edge.
        port.scroll_units(-1000)
        port.scroll_units(1)
        self.root.update()
        self.assertAlmostEqual(canvas.canvasy(0), 16, delta=1)

    def test_window_grows_on_roomy_monitor_but_respects_small_work_area(self):
        from ccc.ui import _main_window_size
        self.assertEqual(_main_window_size((0,0,1920,1040), 1), (1310,850))
        for work,scale in (((-1280,0,0,720),1),((300,60,1260,700),1.5)):
            w,h=_main_window_size(work,scale)
            self.assertGreater(w,0)
            self.assertGreater(h,0)
            self.assertLess(w,work[2]-work[0])
            self.assertLess(h,work[3]-work[1])

    def test_rapid_navigation_only_refreshes_latest_and_keeps_one_visual_page(self):
        nav=Navigation(self.root, 1, lambda *_:None)
        pages=[nav.page(name) for name in ("概览","额度历史","用量统计")]
        nav.select(pages[0])
        self.root.update()
        calls=[]
        nav.on_change=lambda:calls.append(nav.select())
        for i in range(45):
            nav.select(pages[(i+1)%3])
        nav.select(pages[2])
        self.root.update()
        print("BENCH: 46 rapid navigation intents:",len(calls),"content refresh callbacks")
        self.assertEqual(calls,[str(pages[2])])
        self.assertEqual([p for p in pages if p.winfo_ismapped()],[pages[2]])
        nav.select(pages[2]);self.root.update()
        self.assertEqual(len(calls),1)
