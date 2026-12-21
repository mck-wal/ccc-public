"""Windows/Tk smoke for the main CCC screens and browse-position regressions."""
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
import unittest

from ccc import ui,usage_ui,projects_ui,follow_ui
from ccc.store import Store
from tests.test_appointment_ui import walk,widget_with_text


class UiSmokeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/"test.sqlite")
        self.addCleanup(self.store.close)
        self.store.set(account="test",appointment_default_cwd=self.temp.name)
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: "+str(exc))
        self.errors=[]
        self.root.report_callback_exception=lambda *exc:self.errors.append(exc)
        def cleanup():
            for callback in self.root.tk.call("after","info"):
                self.root.tk.call("after", "cancel", callback)
            self.root.destroy()
        self.addCleanup(cleanup)

    def test_all_main_pages_and_group_tabs_render_at_smallest_supported_size(self):
        ui.build(self.root,self.store,lambda *_:None,lambda:False,lambda _value:None,lambda:None)
        self.root.update()
        width,height=self.root.minsize()
        self.root.geometry(f"{width}x{height}")
        self.root.update()
        screens={
            "概览":(),"用量统计":(),"自动开启用量":(),"额度历史":(),
            "任务中心":(),"运行记录":(),
            "更多工具":("统计与导出","项目","上下文","跟踪"),
            "设置":("常规","继续原会话的提示词","低额度收尾提醒","关于与更新"),
        }
        for label,subpages in screens.items():
            with self.subTest(page=label):
                button=widget_with_text(self.root,label,(tk.Button,ttk.Button))
                button.invoke()
                self.root.update()
                self.assertTrue(button.winfo_viewable())
                if subpages:
                    book=next(w for w in walk(self.root)
                              if isinstance(w,ttk.Notebook) and w.winfo_viewable())
                    self.assertEqual(tuple(book.tab(t,"text") for t in book.tabs()),subpages)
                    for tab in book.tabs():
                        book.select(tab)
                        self.root.update()
                        self.assertTrue(book.nametowidget(tab).winfo_viewable())
        self.assertEqual(self.errors,[])

    def test_single_appointment_stays_available_without_bulk_chain_entry(self):
        ui.build(self.root,self.store,lambda *_:None,lambda:False,lambda _value:None,lambda:None)
        self.root.update()
        buttons=[w for w in walk(self.root) if isinstance(w,(tk.Button,ttk.Button))]
        captions={w.cget("text") for w in buttons}
        self.assertFalse({"按顺序预约多个任务","创建任务链"} & captions)
        next(w for w in buttons if w.winfo_ismapped() and w.cget("text")=="＋ 预约新对话").invoke()
        self.root.update()
        self.assertTrue(any(isinstance(w,tk.Toplevel) and w.title()=="预约新对话" for w in walk(self.root)))
        self.assertEqual(self.errors,[])

    def test_radar_history_and_opening_render_distinct_icons(self):
        from ccc.ui_style import icon
        for scale in (1,1.5,2):
            icons={name:icon(self.root,name,"#ffffff",scale)
                   for name in ("重置雷达","额度历史","自动开启用量")}
            masks={name:{(x,y) for x in range(i.width()) for y in range(i.height())
                         if not i.transparency_get(x,y)} for name,i in icons.items()}
            self.assertEqual(len({frozenset(mask) for mask in masks.values()}),3)
            pane=round(4*scale),round(8*scale)
            self.assertIn(pane,masks["自动开启用量"])
            sonar=masks["重置雷达"]
            center=round(9*scale)
            for y in (3,7,11):
                self.assertIn((center,round(y*scale)),sonar)
            for y in (5,9,15):
                self.assertNotIn((center,round(y*scale)),sonar)
            self.assertNotIn((center,round(15*scale)),sonar)
            self.assertIn((center,round(15*scale)),masks["额度历史"])

    def test_raw_usage_view_renders_and_reselection_starts_at_latest(self):
        now=time.time()
        data=[{"turn":str(i),"ts":now-i*60,"title":f"会话 {i}","model":"gpt-test",
               "input":12,"cached":4,"output":3,"reasoning":0,"total":15}
              for i in range(40)]
        self.store.usage_rows=lambda _since:data
        self.root.geometry("800x280")
        refresh=usage_ui.build(self.root,self.store)
        self.root.update()
        mode=next(w for w in walk(self.root) if isinstance(w,ttk.Combobox)
                  and "轮次明细" in w.cget("values"))
        mode.set("轮次明细")
        self.root.update()
        table=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview))
        self.assertEqual(table.get_children()[0],"turn_0")
        self.assertEqual(len(table.get_children()),40)
        table.yview_moveto(.4)
        table.selection_set("turn_18")
        pos=table.yview()[0]
        self.store.set(test_refresh_revision=1)
        data[18]["total"]=12000
        refresh()
        self.root.update()
        self.assertAlmostEqual(table.yview()[0],pos,places=2)
        self.assertEqual(table.selection(),("turn_18",))
        mode.set("模型汇总")
        mode.set("轮次明细")
        self.root.update()
        self.assertEqual(table.yview()[0],0.0)
        self.assertEqual(self.errors,[])

    def test_project_refresh_keeps_the_viewport_and_does_not_rebuild_unchanged_rows(self):
        self.root.geometry("730x200")
        data=[{"folder":f"分组 {i:02}","state":"done"} for i in range(42)]
        self.store.jobs=lambda:data
        opened=[]
        refresh=projects_ui.build(self.root,self.store,opened.append)
        self.root.update()
        table=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview))
        table.yview_moveto(.45)
        row=table.get_children()[20]
        table.selection_set(row)
        table.focus_force()
        self.root.update()
        table.event_generate("<Return>")
        self.assertEqual(opened,["分组 20"])
        # A background check should not bring a selected row back onscreen.
        table.yview_moveto(.68)
        before=table.yview()[0]
        refresh()
        data[20]["state"]="pause"
        refresh()
        self.root.update()
        self.assertAlmostEqual(table.yview()[0],before,places=2)
        self.assertEqual(table.selection(),(row,))

    def test_model_ranking_footer_is_separate_and_rows_fit_at_each_scale(self):
        from ccc.cards_ui import _CardsPage
        from types import SimpleNamespace
        original_scale = self.root.tk.call("tk", "scaling")
        page = _CardsPage(self.root, self.store)
        page._show_load_state("ready")
        page._open_tools("daily")
        model_tab = page.model_canvas.master
        book = model_tab.master
        self.assertIsInstance(book, ttk.Notebook)
        book.select(model_tab)
        self.root.update()
        self.assertTrue(page.model_canvas.winfo_viewable())
        models = [
            {"model": f"chatgpt-web/gpt-long-model-name-{i}-instant", "total": 650_000_000 // (i+1)}
            for i in range(9)
        ]
        try:
            for scale, size in [(1.0, "780x570"), (1.333, "1460x974"), (2.0, "890x650"), (2.667, "1020x720")]:
                self.root.tk.call("tk", "scaling", scale)
                self.root.geometry(size)
                for count in (0, 3, 7, 9, 2, 9):
                    with self.subTest(scale=scale, count=count):
                        page.model_data = models[:count]
                        page._draw_models()
                        self.root.update()
                        chart = page.model_canvas
                        footer = page.model_footer
                        rows = chart.find_withtag("rank-model")
                        values = chart.find_withtag("rank-count")
                        self.assertEqual(len(rows), min(count, 7))
                        self.assertEqual(len(values), len(rows))
                        self.assertEqual(bool(footer.winfo_ismapped()), count > 7)
                        if count > 7:
                            self.assertGreaterEqual(footer.winfo_y(), chart.winfo_y()+chart.winfo_height()+4)
                        previous_bottom = 0
                        for left, right, hit in zip(rows, values, page.model_hitboxes, strict=True):
                            label, value = chart.bbox(left), chart.bbox(right)
                            self.assertGreaterEqual(label[1], previous_bottom + 2)
                            self.assertGreaterEqual(label[0], 0)
                            self.assertLess(label[2], value[0])
                            self.assertLessEqual(value[2], chart.winfo_width())
                            self.assertLessEqual(max(label[3], value[3]), chart.winfo_height()-2)
                            self.assertLessEqual(hit[0], label[1])
                            self.assertGreaterEqual(hit[1], label[3])
                            previous_bottom = label[3]
                        if rows:
                            y = int(sum(page.model_hitboxes[-1][:2]) / 2)
                            self.assertEqual(page._model_clicked(SimpleNamespace(y=y)), "break")
                            self.assertEqual(page.model_var.get(), models[min(count, 7)-1]["model"])
                            self.assertIsNone(page._model_clicked(SimpleNamespace(y=chart.winfo_height())))
                            page.model_var.set("全部模型")
        finally:
            self.root.tk.call("tk", "scaling", original_scale)
        self.assertEqual(self.errors, [])

    def test_daily_chart_distinguishes_an_unobserved_date_from_reported_zero(self):
        from ccc.cards_ui import _CardsPage
        self.root.geometry("960x660")
        page=_CardsPage(self.root,self.store)
        self.root.update()
        page.daily_series=[
            {"day":"2026-12-01","models":{},"total":0},
            {"day":"2026-12-02","models":{"demo":0},"total":0},
        ]
        page._prepare_daily_series()
        page._draw_daily()
        self.root.update()
        chart=page.daily_canvas
        self.assertEqual([chart.itemcget(i,"text") for i in chart.find_withtag("daily-amount")],
                         ["—","0"])

    def test_tracking_has_scrollbars_and_keeps_scroll_position_after_poll(self):
        self.root.geometry("520x235")
        ids=[f"00000000-0000-0000-0000-{i:012}" for i in range(10)]
        self.store.set(following=dict.fromkeys(ids,1))
        refresh=follow_ui.build(self.root,self.store,lambda:None)
        self.root.update()
        table=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview))
        self.assertTrue(table.cget("xscrollcommand"))
        self.assertTrue(table.cget("yscrollcommand"))
        table.yview_moveto(.55)
        table.selection_set(ids[-1])
        before=table.yview()[0]
        self.store.activity[ids[-1]]={"tid":ids[-1],"model":"demo","state":"完成","ts":1,"checked":2}
        refresh()
        self.root.update()
        self.assertAlmostEqual(table.yview()[0],before,places=2)
        self.assertEqual(table.selection(),(ids[-1],))
