"""Validate visible control bounds, not just creation of a Tk widget."""
import tempfile
from datetime import date
from types import SimpleNamespace
import tkinter as tk
from pathlib import Path
from tkinter import ttk
import unittest
from contextlib import closing
from unittest.mock import patch

from ccc import cards_ui, restore_ui, rules_ui, status_ui, timeline_ui, token_pricing
from ccc.radar_ui import RadarPanel
from ccc.store import Store


def descendants(parent):
    for w in parent.winfo_children():
        yield w
        yield from descendants(w)


def control(parent,text):
    return next(w for w in descendants(parent)
                if isinstance(w,(tk.Button,ttk.Button,ttk.Checkbutton))
                and w.cget("text")==text)


class DialogFit(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as e:
            self.skipTest(str(e))
        saved=self.root.tk.call('tk','scaling')
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.root.tk.call,'tk','scaling',saved)
        self.root.geometry("850x640+115+65")
        self.root.update()

    def fits(self,w,area):
        self.assertTrue(w.winfo_ismapped(),w)
        self.assertGreater(w.winfo_height(),2)
        for pos,size in (("winfo_rootx","winfo_width"),("winfo_rooty","winfo_height")):
            start=getattr(w,pos)()
            low=getattr(area,pos)()
            self.assertGreaterEqual(start,low-1,str(w))
            self.assertLessEqual(start+getattr(w,size)(),low+getattr(area,size)()+1,(str(w),pos,start,low,getattr(w,size)(),getattr(area,size)()))

    def open_radar(self,sizing,scale):
        self.root.tk.call("tk","scaling",scale)
        style=ttk.Style(self.root)
        style.configure("TLabel",font=("Microsoft YaHei UI",15))
        style.configure("TButton",font=("Microsoft YaHei UI",12),padding=6)
        style.configure("TCheckbutton",font=("Microsoft YaHei UI",12))
        panel=RadarPanel(self.root,on_notify_changed=lambda value:None)
        panel.pack()
        with patch("ccc.dialog_position.monitor_work_area",return_value=sizing):
            win=panel._help()
        self.root.update()
        return win

    def test_radar_high_scaling_opens_with_both_links_and_checkbox_visible(self):
        win=self.open_radar((0,0,1450,980),2.0)
        canvas=next(w for w in descendants(win) if isinstance(w,tk.Canvas))
        self.assertGreater(win.winfo_height(),285)
        for t in ("打开 CodexRadar","打开预测来源","重置预告通知"):
            self.fits(control(win,t),canvas)
        self.fits(control(win,"关闭"),win)
        self.assertAlmostEqual(canvas.yview()[0],0)

    def test_radar_short_work_area_keeps_footer_and_scrolls_to_last_setting(self):
        win=self.open_radar((0,0,730,460),2.65)
        canvas=next(w for w in descendants(win) if isinstance(w,tk.Canvas))
        self.assertLessEqual(win.winfo_rooty()+win.winfo_height(),460)
        self.assertLess(canvas.yview()[1],1)
        self.fits(control(win,"关闭"),win)
        canvas.yview_moveto(1)
        self.root.update()
        self.fits(control(win,"重置预告通知"),canvas)
        self.fits(control(win,"关闭"),win)

    def test_primary_actions_remain_inside_work_area_on_short_screen(self):
        with tempfile.TemporaryDirectory() as d, closing(Store(Path(d)/"db.sqlite3")) as db:
            db.set(account="demo",catalog={})
            with patch("ccc.dialog_position.monitor_work_area",return_value=(0,0,765,475)):
                cases=(
                    (status_ui.show(self.root,lambda:"snapshot"),"关闭"),
                    (restore_ui.open_restore(self.root,db,lambda:None),"确认导入"),
                    (rules_ui.open_rules(self.root,db,lambda:None),"保存"),
                    (timeline_ui.show(self.root,db,1,"summary","","pending",lambda:None),"立即只读复核"),
                )
            self.root.update()
            for win,label in cases:
                self.fits(control(win,label),win)
                self.assertLessEqual(win.winfo_rooty()+win.winfo_height(),475)


    def test_price_and_radar_detail_keep_close_available(self):
        radar=RadarPanel(self.root)
        radar.pack()
        radar.selected=date(2026,12,19)
        radar.events={radar.selected:[(1,"重置",{"title":"sample","start":"2026-12-19","url":""})]}
        page=SimpleNamespace(page=self.root,price_report=token_pricing.summarize_prices(()))
        with patch("ccc.dialog_position.monitor_work_area",return_value=(0,0,720,410)):
            day=radar._show_day()
            cards_ui._CardsPage._show_prices(page)
        self.root.update()
        prices=next(w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel) and "费用明细" in w.title())
        self.fits(control(day,"关闭"),day)
        self.fits(control(prices,"关闭"),prices)


    def test_shared_viewport_limits_drag_and_fractional_wheel_when_content_shrinks(self):
        from ccc.scroll_viewport import FrameViewport
        from ccc.wheel_guard import _scroll_view
        from types import SimpleNamespace

        holder=ttk.Frame(self.root)
        holder.pack(fill="both",expand=True)
        holder.rowconfigure(0,weight=1)
        holder.columnconfigure(0,weight=1)
        canvas=tk.Canvas(holder,bd=0,highlightthickness=0)
        canvas.grid(row=0,column=0,sticky="nsew")
        scroll=ttk.Scrollbar(holder,command=canvas.yview)
        body=ttk.Frame(canvas)
        label=ttk.Label(body,text="首项")
        label.pack()
        last=ttk.Label(body,text="最后一项")
        padding=ttk.Frame(body,height=1900)
        viewport=FrameViewport(canvas,body,scroll)
        self.root.update()
        for delta in (-40,-40,-40,-2400):
            _scroll_view(canvas,SimpleNamespace(delta=delta))
        canvas.yview_moveto(1.0)
        self.root.update()
        self.assertEqual(canvas.canvasy(0),0)
        self.assertFalse(scroll.winfo_ismapped())
        padding.pack()
        last.pack()
        self.root.update()
        self.assertTrue(scroll.winfo_ismapped())
        viewport.scroll_units(10000)
        self.root.update()
        self.assertAlmostEqual(canvas.canvasy(0)+canvas.winfo_height(),body.winfo_reqheight(),delta=1)
        self.fits(last,canvas)
        padding.pack_forget()
        self.root.update()
        self.assertFalse(scroll.winfo_ismapped())
        self.assertEqual(canvas.yview(),(0.0,1.0))
        self.assertEqual(canvas.canvasy(0),0)
        self.fits(label,canvas)
