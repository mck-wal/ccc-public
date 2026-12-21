"""Real peer widgets + native scrollbar; no account, foreground or simulated screenshot."""
import ctypes
import os
import sys
import tkinter as tk
import unittest
from ctypes import wintypes as W
from time import perf_counter, sleep
from tkinter import ttk
from unittest.mock import patch

from ccc.scroll_viewport import FrameViewport, dashboard_body


def _gdi_pixels(widget, points):
    # Read existing pixels, not PrintWindow/WM_PRINT (they can force a repaint
    # and would turn a stale live image into a false pass). Client DC, no screen
    # capture, no mouse, no desktop switch. Include pixels of child windows.
    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    u.GetDCEx.argtypes = (W.HWND, W.HRGN, W.DWORD)
    u.GetDCEx.restype = W.HDC
    u.ReleaseDC.argtypes = (W.HWND, W.HDC)
    g.GetPixel.argtypes = (W.HDC, ctypes.c_int, ctypes.c_int)
    g.GetPixel.restype = W.DWORD
    hwnd = widget.winfo_id()
    dc = u.GetDCEx(hwnd, None, 0x0002)  # DCX_CACHE; no DCX_CLIPCHILDREN
    if not dc:
        raise ctypes.WinError()
    try:
        return tuple(g.GetPixel(dc, x, y) for x, y in points)
    finally:
        u.ReleaseDC(hwnd, dc)


@unittest.skipIf(sys.platform == "win32" and os.environ.get("CCC_ISOLATED_UI") != "1",
                 "run Windows GUI tests via tests/run_windows_isolated.py")
class ViewportPaint(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.geometry("800x420+30+30")
        self.root.rowconfigure(0, weight=1)
        self.root.columnconfigure(0, weight=1)
        self.canvas = c = tk.Canvas(self.root, bd=0, highlightthickness=0)
        c.grid(row=0, column=0, sticky="nsew")
        self.bar = ttk.Scrollbar(self.root, command=c.yview)
        self.body = (tk.Frame(c, width=700, height=18000, bg="#111111")
                     if self._testMethodName.endswith("_stock")
                     else dashboard_body(c, "#111111", width=700, height=18000))
        self.port = FrameViewport(c, self.body, self.bar)
        self.root.update()

    def drag(self, position):
        self.root.tk.call(self.bar.cget("command"), "moveto", position)

    def test_rerender_can_clear_all_rows_without_leaking_or_removing_backing(self):
        row=tk.Label(self.body,text="First row")
        row.place(x=10,y=0)
        self.root.update()
        self.assertEqual(self.body.winfo_children(),[row])
        for child in self.body.winfo_children():
            child.destroy()
        self.body.configure(height=125)
        self.root.update()
        self.assertEqual(self.body.winfo_children(),[])
        if hasattr(self.body,"_bands"):
            self.assertEqual(len(self.body._bands),1)
            self.assertTrue(self.body._bands[0].winfo_ismapped())
        self.body.configure(height=18000)
        row=tk.Label(self.body,text="Replacement")
        row.place(x=10,y=0)
        self.root.update()
        self.assertEqual(self.body.winfo_children(),[row])

    def test_thumb_wheel_and_native_page_commands_share_position(self):
        c, p = self.canvas, self.port
        with patch.object(c, "yview_moveto", wraps=c.yview_moveto) as moves:
            p.scroll_units(50)
            for i in range(80):
                self.drag(i/100)
            self.drag(.2)
            p.scroll_units(1)
            self.root.update()
            self.assertEqual(moves.call_count, 1)
            self.assertAlmostEqual(c.canvasy(0), p.height*.2+16, delta=1)
        self.drag(.4)
        self.root.tk.call(self.bar.cget("command"), "scroll", "1", "pages")
        self.root.update()
        self.assertGreater(c.canvasy(0), p.height*.4+100)
        self.drag(.9)
        p.refresh(top=True)
        self.root.update()
        self.assertEqual(c.canvasy(0), 0)

    @unittest.skipUnless(sys.platform == "win32" and os.environ.get("CCC_ISOLATED_UI")=="1",
                         "pixel reads only on a private Windows desktop")
    def test_live_pixels_stock(self):
        self.check_live_pixels()

    @unittest.skipUnless(sys.platform == "win32" and os.environ.get("CCC_ISOLATED_UI")=="1",
                         "pixel reads only on a private Windows desktop")
    def test_live_pixels_dashboard(self):
        self.check_live_pixels()

    def check_live_pixels(self):
        # A long Frame of native siblings, with unambiguously different colors
        # and text comparable to the summary cards on the usage page. Predict
        # each expected pixel from document coordinates, not a second capture.
        n, band = 120, 150
        palette = [((i*47+37)%239+8, (i*83+53)%239+8, (i*29+97)%239+8) for i in range(n)]
        for i, rgb in enumerate(palette):
            frame=tk.Frame(self.body, bd=0, bg="#%02x%02x%02x"%rgb)
            frame.place(x=0,y=i*band,relwidth=1,height=band-14)
            tk.Label(frame,text=f"Usage {i} / 700.91",bg=frame["bg"]).place(x=8,y=12)
            # Vary the bar length and a 9px stripe within each row. A displaced
            # sub-row can be wrong even if most of its parent background matches.
            chart=tk.Canvas(frame,bd=0,highlightthickness=0,bg=frame["bg"],width=350,height=40)
            chart.place(x=160,y=54)
            chart.create_rectangle(0,8,30+(i*59)%320,17,fill="#24bed3",outline="")
        self.root.update()
        def samples():
            top=int(self.canvas.canvasy(0))
            coords=[(x,y) for y in range(7,self.canvas.winfo_height()-1,7)
                    if (top+y)%band not in (0,band-1) for x in (180,240,350,620)]
            expected=[]
            for x,y in coords:
                row,within=divmod(top+y,band)
                rgb=((17,17,17) if within>=band-14 else
                     (36,190,211) if 62<=within<71 and 160<=x<190+(row*59)%320 else palette[row])
                expected.append(sum(v<<(8*j) for j,v in enumerate(rgb)))
            expected=tuple(expected)
            return _gdi_pixels(self.canvas,coords),expected
        def checked_samples(phase):
            # Windows can momentarily clip the DC even on its own private
            # desktop. Reacquire only for CLR_INVALID, and never recover a
            # failed RGB comparison by re-reading or forcing a redraw.
            deadline=perf_counter()+.6
            while True:
                actual,reference=samples()
                readable=[(a,e) for a,e in zip(actual,reference) if a!=0xFFFFFFFF]
                self.assertEqual([(hex(a),hex(e)) for a,e in readable if a!=e],[],
                                 f"Stale viewport at {phase}")
                if len(readable)>=len(reference)//3:
                    return len(readable),len(reference)-len(readable),reference[0]
                if perf_counter()>=deadline:
                    self.skipTest(f"Unable to read sufficient live pixels ({phase}); no visual pass")
                sleep(.012)
        checked_samples("baseline")
        timings=[]; tested=0; ignored=0; distinct=set()
        for i in range(32):
            t=perf_counter()
            if i%2:
                for j in range(13):
                    self.port.scroll_units((11 if i%4==1 else -5)+j)
            else:
                for k in range(12):
                    self.drag(((i*17+k*7)%90)/100)
            self.root.update()
            timings.append((perf_counter()-t)*1000)
            valid,clipped,first=checked_samples(f"burst {i}")
            distinct.add(first)
            ignored+=clipped
            tested+=valid
        self.assertGreater(len(distinct),8)
        print(f"PIXELS {type(self.body).__name__} Tk {self.root.tk.call('package','present','Tk')}: {tested} GDI samples, "
              f"{ignored} clipped; 32 sampled frames; median {sorted(timings)[16]:.1f} ms, "
              f"p95 {sorted(timings)[30]:.1f} ms")


@unittest.skipUnless(sys.platform == "win32" and os.environ.get("CCC_ISOLATED_UI")=="1",
                     "actual usage pane pixel test runs only on a private desktop")
class DashboardPaint(unittest.TestCase):
    def test_chart_amounts_do_not_leave_strips_on_top_after_mixed_navigation(self):
        from ccc.cards_ui import _CardsPage
        from types import SimpleNamespace
        root=tk.Tk()
        self.addCleanup(root.destroy)
        root.geometry("1030x660+50+25")
        page=_CardsPage(root,None)
        page._show_load_state("ready")
        root.update()
        page.daily_series=[{"day":f"2026-12-{i:02d}","models":{"model":7009100+i},
                            "total":7009100+i} for i in range(1,24)]
        page._prepare_daily_series()
        page._draw_daily()
        page.form_view.invalidate()  # synthetic fixture changes bypass the normal snapshot callback
        root.update()
        c,p=page.scroll,page.form_view
        coords=[(x,y) for y in range(20,min(430,c.winfo_height()-3),9)
                for x in range(100,min(920,c.winfo_width()-3),11)]
        self.assertGreater(len(coords),1000)
        def get():
            deadline=perf_counter()+.6
            while True:
                rgb=_gdi_pixels(c,coords)
                if sum(v!=0xffffffff for v in rgb)>len(rgb)*.7:
                    return rgb
                if perf_counter()>=deadline:
                    self.skipTest("Cannot read actual private usage pane; no visual pass")
                sleep(.012)
        before=get()
        self.assertGreater(len(set(before)-{0xffffffff}),8)
        self.assertEqual(c.winfo_children(),[],"scrollable report must have no native child HWND")
        chart_top=next(y for name,y,h in page.overview_scene._layout(p.width)[3] if name=="daily")
        mid=max(0,min(p.height-c.winfo_height(),chart_top))
        self.assertGreater(mid,100)
        checked=0
        for repeat in range(3):
            for _ in range(25):
                p.scroll_wheel(SimpleNamespace(delta=-120))
            root.tk.call(p.bar.cget("command"),"moveto",mid/p.height)
            root.update()
            chart=get()
            changed=sum(a!=b for a,b in zip(before,chart) if 0xffffffff not in (a,b))
            self.assertGreater(changed,len(coords)*.06,"invalid control: chart resembles top")
            for i in range(28):
                root.tk.call(p.bar.cget("command"),"moveto",i/32)
            p.scroll_units(-100000)
            root.update()
            self.assertEqual(c.canvasy(0),0)
            after=get()
            pairs=[(a,b) for a,b in zip(before,after) if 0xffffffff not in (a,b)]
            self.assertGreater(len(pairs),len(coords)//2)
            self.assertEqual(sum(a!=b for a,b in pairs),0,"actual chart/header left different pixels")
            checked+=len(pairs)
        print(f"DASHBOARD {root.tk.call('package','present','Tk')}: {checked} actual usage pane pixels "
              "matched the pre-scroll screenshot over three trips across the chart")
