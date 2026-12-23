"""Geometry and timing checks for header hints; mapped controls stay on a private desktop."""
import os
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

from ccc.hover_help import visible_client


class HelpGeometry(unittest.TestCase):
    def test_visible_hint_bounds_clip_to_target_monitor_in_client_coordinates(self):
        self.assertEqual(visible_client((-80,-30),(600,400),(0,0,1200,800)),(86,36,594,394))
        self.assertEqual(visible_client((1100,100),(600,400),(0,0,1200,800)),(6,6,94,394))
        self.assertIsNone(visible_client((1500,0),(200,400),(0,0,1200,800)))


@unittest.skipIf(sys.platform=="win32" and os.getenv("CCC_ISOLATED_UI")!="1","private desktop only")
class HelpAndMotion(unittest.TestCase):
    def new_root(self, geometry):
        root=tk.Tk()
        root.geometry(geometry)
        self.addCleanup(root.destroy)
        return root

    def test_fee_hint_glyph_and_hit_area_follow_title_not_amount_font(self):
        from ccc.cards_ui import _CardsPage
        for scale in (1.0,1.5,2.0):
            root=self.new_root("840x620+20+20")
            root.tk.call("tk","scaling",scale)
            page=_CardsPage(root,None)
            page._show_load_state("ready")
            root.update()
            scene,c=page.overview_scene,page.scroll
            page.price_value.set("US$1,069.53 至 US$2,020.97")
            for width in (375,620,1250):
                scene.paint(0,width,400)
                glyph=next(i for i in c.find_withtag(scene._fee_tag) if c.type(i)=="text")
                hit=next(i for i in c.find_withtag(scene._fee_tag) if c.type(i)=="rectangle")
                title=next(i for i in c.find_withtag(scene.tag)
                           if c.type(i)=="text" and c.itemcget(i,"text").startswith("API "))
                g,t,h=c.bbox(glyph),c.bbox(title),c.bbox(hit)
                self.assertLessEqual(abs((g[1]+g[3]-t[1]-t[3])/2),1)
                self.assertLessEqual(abs((g[1]+g[3]-h[1]-h[3])/2),1)
                self.assertLessEqual(abs((g[0]+g[2]-h[0]-h[2])/2),1)
                self.assertGreaterEqual(g[0],t[2]+1)
                self.assertGreaterEqual(h[2]-h[0],g[2]-g[0]+4)
                self.assertEqual(c.itemcget(hit,"fill"),"#181c20")
                self.assertLessEqual(h[3],min(c.bbox(i)[1] for i in c.find_withtag("ccc-fee-value")))
            root.withdraw()

    def test_mapped_hint_stays_inside_partial_monitor_and_wraps_all_text(self):
        from ccc.hover_help import help_badge
        root=self.new_root("440x300+20+20")
        b=help_badge(root,"全量估价说明","费用按公开 API 单价估算，不是实际账单。"*4)
        b.pack(side="right")
        root.update()
        x,y=root.winfo_rootx(),root.winfo_rooty()
        with patch("ccc.hover_help.monitor_work_area",return_value=(x+35,y,x+435,y+265)):
            b.ccc_help._show()
            root.update_idletasks()
        pop=b.ccc_help._popup
        self.assertTrue(pop.winfo_viewable())
        self.assertGreaterEqual(pop.winfo_rootx(),x+41)
        self.assertLessEqual(pop.winfo_rootx()+pop.winfo_width(),x+429)
        self.assertGreaterEqual(pop.winfo_rooty(),y+6)
        self.assertLessEqual(pop.winfo_rooty()+pop.winfo_height(),y+259)
        label=b.ccc_help._popup_label
        self.assertEqual(label.winfo_height(),label.winfo_reqheight())
        self.assertGreaterEqual(label.winfo_width(),label.winfo_reqwidth())

    def test_navigation_fade_is_latest_only_and_respects_reduced_motion(self):
        from ccc.dashboard import BLUE,Navigation
        root=self.new_root("850x600+20+20")
        nav=Navigation(root,1,lambda *_:None)
        a,b,c=(nav.page(n) for n in ("概览","重置雷达","用量统计"))
        nav.select(a);root.update()
        with patch("ccc.ui_style.motion_allowed",return_value=True):
            nav.select(b);root.update_idletasks()
            self.assertIsNotNone(nav._accent_token)
            nav.select(c);root.update_idletasks()
            self.assertIsNotNone(nav._accent_token)
            root.after(160,root.quit);root.mainloop()
            self.assertIsNone(nav._accent_token)
            self.assertEqual(nav.indicators[c]["bg"],BLUE)
            self.assertEqual([p for p in (a,b,c) if p.winfo_ismapped()],[c])
        with patch("ccc.ui_style.motion_allowed",return_value=False):
            nav.select(a);root.update_idletasks()
            self.assertIsNone(nav._accent_token)
            self.assertEqual(nav.indicators[a]["bg"],BLUE)

    def test_shutdown_can_cancel_pending_transition_from_toplevel(self):
        from ccc.dashboard import Navigation
        root=tk.Tk()
        try:
            root.geometry("850x600+20+20")
            nav=Navigation(root,1,lambda *_:None)
            a,b=(nav.page(n) for n in ("概览","任务中心"))
            nav.select(a);root.update()
            with patch("ccc.ui_style.motion_allowed",return_value=True):
                nav.select(b);root.update_idletasks()
                self.assertIsNotNone(nav._accent_token)
                root.after_cancel(nav._accent_token)
        finally:
            # On Windows this previously raised "can't delete Tcl command"
            # when a child double-deleted the toplevel-cancelled command.
            root.destroy()
