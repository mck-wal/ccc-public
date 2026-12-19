"""Tk acceptance using the same appointment entry point the user clicks."""
import tempfile
from time import time
import tkinter as tk
from tkinter import ttk
from pathlib import Path
import unittest
from unittest.mock import patch

from ccc import ui, status_ui
from ccc.dialog_position import _position, monitor_work_area
from ccc.store import Store


def walk(parent):
    for child in parent.winfo_children():
        yield child
        yield from walk(child)


def widget_with_text(parent, text, types=(tk.Label, ttk.Label, ttk.Button)):
    return next(w for w in walk(parent) if isinstance(w, types) and (w.cget("text")==text or getattr(w,"ccc_view_title",None)==text))


class AppointmentUiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: "+str(exc))
        def close_root():
            for callback in self.root.tk.call("after", "info"):
                self.root.after_cancel(callback)
            self.root.destroy()
        self.addCleanup(close_root)
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Store(Path(self.tmp.name)/"queue.sqlite")
        self.addCleanup(self.db.close)
        self.db.set(account="demo",appointment_default_cwd=self.tmp.name)
        ui.build(self.root,self.db,lambda *_:None,lambda:False,lambda _on:None,lambda:None)
        self.root.update()

    def open_dialog(self):
        next(w for w in walk(self.root) if isinstance(w,ttk.Button)
             and w.winfo_ismapped() and w.cget("text")=="＋ 预约新对话").invoke()
        self.root.update()
        return next(w for w in walk(self.root) if isinstance(w,tk.Toplevel) and w.title()=="预约新对话")

    def chooser(self, dialog, title):
        return next(w for w in widget_with_text(dialog,title).master.winfo_children()
                    if isinstance(w,ttk.Combobox))

    def test_appointment_opens_centered_over_offset_owner(self):
        self.root.geometry("880x580+180+100")
        self.root.update()
        dialog = self.open_dialog()
        self.assertGreater(dialog.winfo_rootx(), self.root.winfo_rootx())
        left, top, right, bottom = monitor_work_area(self.root)
        # Taller forms center when possible; otherwise their top is clamped.
        for origin,size,lo,hi in (("winfo_rootx","winfo_width",left,right),
                                  ("winfo_rooty","winfo_height",top,bottom)):
            span=getattr(dialog,size)()
            owner_center=getattr(self.root,origin)()+getattr(self.root,size)()/2
            dialog_center=getattr(dialog,origin)()+span/2
            ideal=owner_center-span/2
            if lo+32<=ideal<=hi-span-12:
                self.assertAlmostEqual(dialog_center,owner_center,delta=3)
            else:
                self.assertLessEqual(abs(dialog_center-owner_center),
                                     max(abs(lo+span/2-owner_center),abs(hi-span/2-owner_center))+3)
        self.assertEqual(dialog.grab_current(),dialog)
        self.assertGreaterEqual(dialog.winfo_x(), left)
        self.assertGreaterEqual(dialog.winfo_y(), top)
        self.assertLessEqual(dialog.winfo_rootx()+dialog.winfo_width(), right)
        self.assertLessEqual(dialog.winfo_rooty()+dialog.winfo_height(), bottom)

    def test_other_dialog_uses_owner_monitor_and_negative_area_clamps(self):
        self.root.geometry("900x620+160+110")
        self.root.update()
        dialog = status_ui.show(self.root, lambda: "test status")
        self.addCleanup(lambda: dialog.destroy() if dialog.winfo_exists() else None)
        self.root.update()
        self.assertAlmostEqual(dialog.winfo_rootx()+dialog.winfo_width()/2,
                               self.root.winfo_rootx()+self.root.winfo_width()/2, delta=3)
        self.assertAlmostEqual(dialog.winfo_rooty()+dialog.winfo_height()/2,
                               self.root.winfo_rooty()+self.root.winfo_height()/2, delta=3)
        self.assertEqual(_position((-120, 650, 300, 100), (-1024, 0, 0, 720),
                                   660, 440, 8, 31), (660, 440, -676, 241))
        self.assertEqual(_position((0, 0, 640, 480), (0, 0, 640, 480),
                                   820, 730, 8, 31), (624, 441, 0, 0))

    def test_default_dialog_exposes_model_and_effort_without_requiring_them(self):
        dialog=self.open_dialog()
        dialog.geometry("390x430")
        self.root.update()
        self.assertTrue(widget_with_text(dialog,"任务内容").winfo_ismapped())
        self.assertTrue(widget_with_text(dialog,"预约时间").winfo_ismapped())
        footer=widget_with_text(dialog,"保存预约").master
        for title in ("模型","推理强度"):
            choice=self.chooser(dialog,title)
            self.assertTrue(choice.winfo_ismapped(),title)
            self.assertLessEqual(choice.winfo_rooty()+choice.winfo_height(),
                                 footer.winfo_rooty(),title)
            self.assertEqual(choice.get(),"请选择模型" if title=="模型" else "请先选模型")
            self.assertEqual(tuple(choice.cget("values")),())
            self.assertEqual(str(choice.cget("state")),"readonly")
        for title in ("对话名称","工作目录","最迟提交","优先级","分组","前置轮次结束后执行"):
            self.assertFalse(widget_with_text(dialog,title).winfo_ismapped(),title)
        advanced=widget_with_text(dialog,"高级选项 ▾")
        advanced.invoke()
        self.root.update()
        self.assertTrue(widget_with_text(dialog,"工作目录").winfo_ismapped())
        advanced.invoke()
        self.root.update()
        self.assertFalse(widget_with_text(dialog,"工作目录").winfo_ismapped())
        self.assertTrue(self.chooser(dialog,"模型").winfo_ismapped())
        self.assertTrue(self.chooser(dialog,"推理强度").winfo_ismapped())
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","使用默认目录的预约")
        with patch("ccc.ui.messagebox.showerror") as err:
            widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        self.assertIn("具体模型",err.call_args.args[1])
        self.assertEqual(self.db.jobs(),[])

    def test_selects_native_model_and_effort_with_advanced_collapsed(self):
        self.db.set(catalog={"gpt-first":["low","xhigh"],"gpt-second":["high"]},catalog_account="demo")
        dialog=self.open_dialog()
        model=self.chooser(dialog,"模型")
        effort=self.chooser(dialog,"推理强度")
        model.set("gpt-first")
        model.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(tuple(effort.cget("values")),("low","xhigh"))
        effort.set("xhigh")
        model.set("gpt-second")
        model.event_generate("<<ComboboxSelected>>")
        self.root.update()
        self.assertEqual(tuple(effort.cget("values")),("high",))
        self.assertEqual(effort.get(),"high")
        effort.set("high")
        self.assertFalse(widget_with_text(dialog,"工作目录").winfo_ismapped())
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","手选模型的新预约")
        widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        [job]=self.db.jobs()
        self.assertEqual((job["title"],job["model"],job["effort"],job["cwd"]),
                         ("","gpt-second","high",self.tmp.name))

    def test_collapsed_dialog_has_no_empty_overscroll_after_expand_and_shrink(self):
        dialog=self.open_dialog()
        basic=widget_with_text(dialog,"任务内容")
        switch=widget_with_text(dialog,"高级选项 ▾")
        canvas=next(w for w in walk(dialog) if isinstance(w,tk.Canvas))
        dialog.geometry("660x860")
        self.root.update()
        offset=basic.winfo_rooty()-canvas.winfo_rooty()
        self.assertLess(offset,35)
        self.assertEqual(canvas.yview(),(0.0,1.0))
        self.assertFalse(canvas._ccc_frame_viewport.bar.winfo_ismapped())
        canvas.yview_moveto(1)
        for _ in range(12):
            basic.event_generate("<MouseWheel>",delta=-120)
        self.root.update()
        self.assertEqual(basic.winfo_rooty()-canvas.winfo_rooty(),offset)
        self.assertEqual(canvas.canvasy(0),0)
        switch.invoke()
        dialog.geometry("480x440")
        self.root.update()
        self.assertTrue(canvas._ccc_frame_viewport.bar.winfo_ismapped())
        canvas.yview_moveto(1)
        self.root.update()
        self.assertGreater(canvas.canvasy(0),0)
        view=canvas._ccc_frame_viewport
        self.assertLessEqual(canvas.canvasy(0)+canvas.winfo_height(),view.body.winfo_reqheight()+2)
        switch.invoke()
        dialog.geometry("660x860")
        self.root.update()
        self.assertFalse(view.bar.winfo_ismapped())
        self.assertEqual(canvas.yview(),(0.0,1.0))
        self.assertEqual(canvas.canvasy(0),0)
        self.assertFalse(widget_with_text(dialog,"工作目录").winfo_ismapped())

    def test_web_picker_uses_live_catalog_label_and_preserves_model_id(self):
        web_id="chatgpt-web/gpt-example"
        self.db.set(catalog={"future-local-model":["high"]},catalog_web={web_id:["instant"]},
                    catalog_labels={web_id:"Example"},catalog_account="other-account")
        wrong=self.open_dialog()
        self.assertEqual(tuple(self.chooser(wrong,"模型").cget("values")),())
        wrong.destroy()
        self.db.set(catalog_account="demo")
        dialog=self.open_dialog()
        model=self.chooser(dialog,"模型")
        self.assertEqual(tuple(model.cget("values")),
                         ("future-local-model","Web · Example"))
        model.set("Web · Example")
        model.event_generate("<<ComboboxSelected>>")
        self.root.update()
        effort=self.chooser(dialog,"推理强度")
        self.assertEqual(tuple(effort.cget("values")),("instant",))
        self.assertTrue(any("提交路径未确认" in w.cget("text") and w.winfo_ismapped()
                            for w in walk(dialog) if isinstance(w,tk.Label)))
        effort.set("instant")
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","仅测试保存预约")
        widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        [job]=self.db.jobs()
        self.assertEqual((job["model"],job["effort"]),(web_id,"instant"))

    def set_recommended(self, *, account="demo", age=0, efforts=("low","high")):
        self.db.set(catalog={"other-native":["high"],"new-native":list(efforts)},
                    catalog_labels={"new-native":"New Model"},catalog_account=account,
                    catalog_default="new-native",catalog_at=int(time())-age)

    def test_new_appointment_preselects_and_saves_concrete_native_low(self):
        self.set_recommended()
        dialog=self.open_dialog()
        self.assertEqual(self.chooser(dialog,"模型").get(),"New Model")
        self.assertEqual(self.chooser(dialog,"推理强度").get(),"low")
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","default model test")
        widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        [job]=self.db.jobs()
        self.assertEqual((job["model"],job["effort"]),("new-native","low"))

    def test_recommendation_falls_back_for_stale_cross_account_or_non_native(self):
        for reason, changes in (
            ("stale",{"catalog_at":int(time())-3601}),
            ("cross-account",{"catalog_account":"other"}),
            ("web",{"catalog_default":"chatgpt-web/new-native",
                    "catalog_web":{"chatgpt-web/new-native":["low"]}}),
        ):
            with self.subTest(reason=reason):
                self.set_recommended()
                self.db.set(**changes)
                dialog=self.open_dialog()
                self.assertEqual(self.chooser(dialog,"模型").get(),"请选择模型")
                self.assertEqual(self.chooser(dialog,"推理强度").get(),"请先选模型")
                dialog.destroy()
                self.root.update()

    def test_falls_back_to_first_advertised_effort_without_dummy_choice(self):
        self.set_recommended(efforts=("medium","high"))
        dialog=self.open_dialog()
        model=self.chooser(dialog,"模型")
        effort=self.chooser(dialog,"推理强度")
        self.assertEqual((model.get(),effort.get()),("New Model","medium"))
        self.assertEqual(tuple(effort.cget("values")),("medium","high"))
        self.assertEqual(tuple(model.cget("values")),("other-native","New Model"))
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","concrete effort test")
        widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        [job]=self.db.jobs()
        self.assertEqual((job["model"],job["effort"]),("new-native","medium"))

    def test_explicit_configured_model_wins_only_in_matching_directory(self):
        self.set_recommended()
        self.db.set(catalog_configured={"cwd":self.tmp.name,"model":"other-native"})
        dialog=self.open_dialog()
        self.assertEqual((self.chooser(dialog,"模型").get(),self.chooser(dialog,"推理强度").get()),
                         ("other-native","high"))
        dialog.destroy()
        self.root.update()
        self.db.set(catalog_configured={"cwd":str(Path(self.tmp.name)/"elsewhere"),"model":"other-native"})
        dialog=self.open_dialog()
        self.assertEqual((self.chooser(dialog,"模型").get(),self.chooser(dialog,"推理强度").get()),
                         ("New Model","low"))

    def test_edit_preserves_existing_inheritance_despite_fresh_recommendation(self):
        jid=self.db.add("","previous task",self.tmp.name,"","")
        self.set_recommended()
        widget_with_text(self.root,"任务中心",types=(tk.Button,ttk.Button)).invoke()
        self.root.update()
        tree=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview)
                  and w.exists(str(jid)) and "kind" in w["columns"])
        tree.selection_set(str(jid))
        widget_with_text(self.root,"编辑",types=(ttk.Button,)).invoke()
        self.root.update()
        dialog=next(w for w in walk(self.root) if isinstance(w,tk.Toplevel)
                    and w.title()=="编辑任务")
        self.assertEqual(self.chooser(dialog,"模型").get(),"执行时读取设置")
        self.assertEqual(self.chooser(dialog,"推理强度").get(),"执行时读取设置")
        widget_with_text(dialog,"保存任务").invoke()
        self.root.update()
        [job]=self.db.jobs()
        self.assertEqual((job["id"],job["model"],job["effort"]),(jid,"",""))

    def test_invalid_working_directory_opens_advanced_and_does_not_queue(self):
        self.db.set(appointment_default_cwd=str(Path(self.tmp.name)/"removed"))
        dialog=self.open_dialog()
        next(w for w in walk(dialog) if isinstance(w,tk.Text)).insert("1.0","测试误用目录")
        with patch("ccc.ui.messagebox.showerror") as err:
            widget_with_text(dialog,"保存预约").invoke()
        self.root.update()
        self.assertTrue(widget_with_text(dialog,"工作目录").winfo_ismapped())
        self.assertIn("工作目录不存在",err.call_args.args[1])
        self.assertEqual(self.db.jobs(),[])
