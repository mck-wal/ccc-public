"""Shape-preserving trend rendering and on-curve readouts on both quota pages."""
import tkinter as tk
import unittest

from ccc.quota_chart import paint, sample_at, thin, trend
from ccc.windows_ui import draw_chart


class QuotaTrend(unittest.TestCase):
    def test_curve_keeps_all_samples_and_bounds_without_adding_extrema(self):
        source=[(0,100),(20,84),(36,84),(55,62),(81,43),(100,45)]
        curve=trend(source,3)
        self.assertEqual([p for p in curve if p in source],source)
        self.assertGreater(len(curve),2*len(source))
        for (t0,y0),(t1,y1) in zip(source,source[1:]):
            values=[y for t,y in curve if t0<=t<=t1]
            self.assertEqual(values,sorted(values,reverse=y0>y1))
            self.assertTrue(all(min(y0,y1)<=y<=max(y0,y1) for y in values))
        self.assertTrue(any(0<t<20 and 84<y<100 for t,y in curve))

    def test_equal_time_reset_remains_a_vertical_edge(self):
        source=[(0,74),(4,71),(6,71),(6,100),(8,99)]
        curve=trend(source,10)
        first=curve.index((6,71))
        self.assertEqual(curve[first:first+2],[(6,71),(6,100)])
        self.assertNotIn((6,90),curve)
        self.assertEqual(trend([(1,80)],1),[(1,80)])

    def test_dense_reset_keeps_both_edges_with_other_extrema_in_the_same_pixel(self):
        samples=[(n/100,42) for n in range(1200)]
        samples += [(13,10),(14,75),(14,100),(15,99),(100,30)]
        reduced=thin(samples,3,0,100)
        edge=reduced.index((14,75))
        self.assertEqual(reduced[edge:edge+2],[(14,75),(14,100)])

    def test_gap_never_snaps_to_a_distant_value(self):
        times=[10,30,4000]
        self.assertIsNone(sample_at(times,1800,7))
        self.assertIsNone(sample_at(times,3200,500))
        self.assertEqual(sample_at(times,3999,8),2)
        self.assertEqual(sample_at(times,26,1),1)
        self.assertIsNone(sample_at([],0,5))

    def test_density_reduction_does_not_shift_extreme_across_columns(self):
        points=[(n/100,90) for n in range(1500)]+[(61,40),(62,100),(650,90)]
        result=thin(points,12,0,720)
        self.assertIn((61,40),result)
        self.assertIn((62,100),result)
        self.assertLess(len(result),20)


class ChartReadouts(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.canvas=tk.Canvas(self.root,highlightthickness=0)
        self.canvas.pack(fill="both",expand=True)
        self.status=[]
        self.canvas.quota_report=self.status.append
        self.rows=[
            {"ts":100,"five":0,"week":0,"five_reset":135},
            {"ts":125,"five":80,"week":22,"five_reset":135},
            {"ts":155,"five":2,"week":24,"five_reset":900},
            {"ts":600,"five":None,"week":100},
            {"ts":960,"five":100,"week":0},
        ]

    def values(self,key):
        c=self.canvas
        return [c.itemcget(i,"text") for i in c.find_withtag("quota-value-"+key)]

    def test_readouts_are_on_each_correct_y_at_edges_and_narrow_sizes(self):
        c=self.canvas
        for w,h in ((1200,325),(460,185),(330,159)):
            self.root.geometry(f"{w}x{h}")
            self.root.update()
            self.assertGreaterEqual(c.winfo_width(),w-2)
            paint(c,self.rows,100,960)
            probe=c.quota_probe
            f=probe.frame
            for row in (self.rows[0], self.rows[-1]):
                x=f.x(row["ts"],100,960)
                probe.show(x)
                for key in ("five","week"):
                    value=100-row[key]
                    self.assertEqual(self.values(key),[str(value)+"%"])
                    tx,ty=c.coords(c.find_withtag("quota-value-"+key)[0])
                    self.assertAlmostEqual(ty,f.y(key,value),delta=2)
                    l,t,r,b=c.bbox("quota-value-"+key)
                    self.assertGreaterEqual(l,0)
                    self.assertLessEqual(r,c.winfo_width())
                    self.assertGreaterEqual(t,0)
                    self.assertLessEqual(b,c.winfo_height())
                    self.assertAlmostEqual(c.coords("quota-cursor")[0],x)
                self.assertLess(c.bbox("quota-value-five")[3],c.bbox("quota-value-week")[1])
            probe.leave()
            self.assertFalse(c.find_withtag("quota-cursor"))
            self.assertEqual(self.values("five"),["0%"])
            self.assertEqual(self.values("week"),["100%"])

    def test_null_gap_and_no_data_leave_no_fabricated_label(self):
        self.root.geometry("800x220")
        self.root.update()
        c=self.canvas
        # Exercise the second, window-detail entry point, not just the overview renderer.
        draw_chart(c,[],{"start":100,"reset":960,"samples":self.rows})
        probe=c.quota_probe
        f=probe.frame
        probe.show(f.x(600,100,960))
        self.assertEqual(self.values("five"),[])
        self.assertTrue(c.find_withtag("quota-unknown-five"))
        self.assertEqual(self.values("week"),["0%"])
        probe.show(f.x(440,100,960))
        self.assertEqual(self.status[-1],"此处没有采样")
        self.assertFalse(c.find_withtag("quota-probe"))
        for item in c.find_withtag("quota-trend"):
            coords=c.coords(item)
            self.assertLessEqual(max(coords[::2]),f.x(155,100,960))
        five=c.find_withtag("five")[0]
        coords=c.coords(five)
        points=list(zip(coords[::2],coords[1::2]))
        reset_x=f.x(135,100,960)
        ys=[y for x,y in points if x==reset_x]
        self.assertEqual(ys,[f.y("five",20),f.y("five",100)])
        self.assertTrue(any(x0!=x1 and y0!=y1 for (x0,y0),(x1,y1) in zip(points,points[1:])))
        self.assertTrue(c.find_withtag("reset"))
        draw_chart(c,[])
        self.assertFalse(c.find_withtag("quota-probe"))
        probe.leave()
        self.assertFalse(c.find_withtag("quota-probe"))

    def test_native_pointer_event_snaps_crosshair_to_sample_not_mouse_time(self):
        c=self.canvas
        self.root.geometry("780x240")
        self.root.update()
        paint(c,self.rows,100,960)
        f=c.quota_probe.frame
        probe_x=round(f.x(129,100,960))
        c.event_generate("<Motion>",x=probe_x,y=60)
        self.root.update()
        self.assertEqual(self.values("five"),["20%"])
        self.assertAlmostEqual(c.coords("quota-cursor")[0],f.x(125,100,960))
        self.assertNotAlmostEqual(c.coords("quota-cursor")[0],probe_x)
        c.event_generate("<Leave>")
        self.root.update()
        self.assertEqual(self.values("five"),["0%"])
        self.assertFalse(c.find_withtag("quota-cursor"))
