import os
import sys
import time
import tkinter as tk
import unittest

from ccc.cards_ui import _CardsPage
from ccc.fee_layout import FEE_BASIS, wrap_lines


class AmountWrapping(unittest.TestCase):
    def test_completeness_including_partial_range_and_subcent(self):
        for text in ("US$1,234,567.89 至 US$2,456,789.12（部分）", "< US$0.01", "未估价"):
            for w in (3,7,15,100):
                parts=wrap_lines(text,w,len)
                self.assertEqual("".join(parts).replace(" ",""),text.replace(" ",""))
                self.assertTrue(all(len(part)<=w for part in parts))


@unittest.skipIf(sys.platform=="win32" and os.getenv("CCC_ISOLATED_UI")!="1","inactive desktop only")
class FeeViewport(unittest.TestCase):
    def make_page(self, width=1024, scale=1.35):
        root=tk.Tk()
        self.addCleanup(root.destroy)
        root.tk.call("tk","scaling",scale)
        root.geometry(f"{width}x730+20+20")
        page=_CardsPage(root,None)
        page._show_load_state("ready")
        root.update()
        return root,page

    def test_full_amount_is_on_face_at_various_widths_and_dpis(self):
        for scale in (1.0,1.5,2.0):
            root,page=self.make_page(scale=scale)
            s=page.overview_scene; c=page.scroll
            value="US$1,234,567.89 至 US$2,456,789.12（部分）"
            page.price_value.set(value)
            for w in (375,620,850,1250):
                s.paint(0,w,420)
                rows=c.find_withtag("ccc-fee-value")
                self.assertEqual("".join(c.itemcget(i,"text") for i in rows).replace(" ",""),value.replace(" ",""))
                _,cells,h=s._summary_geometry(w,value)
                x,y,cw,ch,_=cells[1]
                for item in rows:
                    l,t,r,b=c.bbox(item)
                    self.assertGreaterEqual(l,x)
                    self.assertLessEqual(r,x+cw)
                    self.assertGreaterEqual(t,y)
                    self.assertLessEqual(b,y+ch)
                visible=[c.itemcget(i,"text") for i in c.find_withtag(s.tag) if c.type(i)=="text"]
                self.assertFalse(any("公开 API 单价" in t for t in visible))
                self.assertEqual(visible.count("?"),1)
            root.withdraw()

    def test_hover_keyboard_and_scroll_cleanup(self):
        root,page=self.make_page()
        c=page.scroll;s=page.overview_scene
        page.form_view.refresh()
        root.update()
        box=c.bbox(s._fee_tag)
        self.assertIsNotNone(box)
        x,y=(box[0]+box[2])//2,(box[1]+box[3])//2
        c.event_generate("<Motion>", x=x,y=y)
        for _ in range(16):
            root.update()
            time.sleep(.04)
        self.assertTrue(s._fee_hint._showing)
        self.assertEqual(s._fee_hint._popup_label.cget("text"),FEE_BASIS)
        s.translated(0,4)
        self.assertFalse(s._fee_hint._showing)
        s._focus(s._fee_action)
        s._activate(None)
        self.assertTrue(s._fee_hint._showing)
        s.clear()
        self.assertFalse(s._fee_hint._showing)
