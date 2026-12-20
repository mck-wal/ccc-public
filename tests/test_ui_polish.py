"""Native Tk checks for the non-chart UI polish."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from ccc import ui
from ccc.store import Store
from tests.test_appointment_ui import walk, widget_with_text


class UIPolishTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Store(Path(self.tmp.name)/"queue.sqlite")
        self.db.set(account="demo",appointment_default_cwd=self.tmp.name)
        def cleanup():
            self.root.update_idletasks()
            for callback in self.root.tk.call("after","info"):
                try:
                    self.root.after_cancel(callback)
                except TypeError:  # Native Tk timers may carry a Tcl argument list.
                    self.root.tk.call("after","cancel",callback)
            self.root.destroy()
            self.db.close()
            self.tmp.cleanup()
        self.addCleanup(cleanup)
        ui.build(self.root,self.db,lambda *_:None,lambda:False,lambda _on:None,lambda:None)
        self.root.update()

    def navigate(self,title):
        widget_with_text(self.root,title,(tk.Button,)).invoke()
        self.root.update()

    def test_task_filter_states_selection_and_immediate_removal(self):
        self.navigate("任务中心")
        empty=widget_with_text(self.root,"暂无任务，可点击「预约新对话」。")
        self.assertTrue(empty.winfo_ismapped())
        job=self.db.add("native smoke","prompt",self.tmp.name,"","",account="demo")
        self.db.action(job,"cancel")
        self.navigate("概览")
        self.navigate("任务中心")
        self.assertFalse(empty.winfo_ismapped())
        tree=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview) and w.exists(str(job)))
        search=next(w for w in walk(tree.master) if isinstance(w,ttk.Entry) and not isinstance(w,ttk.Combobox))
        search.insert(0,"no match example")
        self.root.update()
        self.assertEqual(tree.get_children(),())
        self.assertTrue(empty.winfo_ismapped())
        self.assertEqual(empty.cget("text"),"没有符合筛选条件的任务。")
        widget_with_text(tree.master,"清除筛选").invoke()
        self.root.update()
        self.assertEqual(tree.get_children(),(str(job),))
        search.insert(0,f"#{job}")
        self.root.update()
        self.assertEqual(tree.get_children(),(str(job),))
        tree.selection_set(str(job))
        self.root.update()
        self.assertTrue(widget_with_text(tree.master,"显示 1 项 · 已选 1 项").winfo_ismapped())
        with patch("ccc.ui.messagebox.askyesno",return_value=True):
            widget_with_text(self.root,"移出列表…").invoke()
        self.assertEqual(tree.get_children(),())

    def test_narrow_settings_wrap_and_scroll_keep_controls_accessible(self):
        self.root.minsize(1,1)
        self.root.geometry("620x330")
        self.navigate("设置")
        backup=widget_with_text(self.root,"备份任务与设置")
        restore=widget_with_text(self.root,"恢复预约草稿")
        self.assertGreaterEqual(restore.winfo_y(),backup.winfo_y())
        for w in backup.master.winfo_children():
            if isinstance(w,ttk.Button):
                self.assertLessEqual(w.winfo_x()+w.winfo_width(),backup.master.winfo_width())
        viewport=next(w for w in walk(self.root) if isinstance(w,tk.Canvas)
                      and str(backup).startswith(str(w)+"."))
        self.assertLess(viewport.yview()[1],1)
        bottom=widget_with_text(self.root,"退出程序")
        bottom.focus_force()
        self.root.update()
        self.assertGreater(viewport.yview()[0],0)
        self.assertLessEqual(bottom.winfo_rooty()+bottom.winfo_height(),
                             viewport.winfo_rooty()+viewport.winfo_height()+1)

    def test_logs_are_labeled_and_colored_by_severity(self):
        from ccc.ui import log_level
        self.assertEqual(log_level("没有发生错误，已保存"),"success")
        self.assertEqual(log_level("等待，需核对"),"warning")
        self.db.log("轮次提交失败")
        self.db.log("正在等待，需核对")
        self.db.log("任务已成功")
        self.navigate("运行记录")
        box=next(w for w in walk(self.root) if isinstance(w,tk.Text) and w.winfo_ismapped())
        for tag,word in (("log-error","失败"),("log-warning","待处理"),("log-success","完成")):
            start,end=box.tag_ranges(tag)[:2]
            self.assertIn(word,box.get(start,end))
        self.assertEqual(box.tag_cget("log-error","foreground"),"#ff9eab")

    def test_logs_keep_visible_entry_when_new_entry_is_prepended(self):
        for i in range(75):
            self.db.log(f"line {i} for scroll regression")
        self.navigate("运行记录")
        box=next(w for w in walk(self.root) if isinstance(w,tk.Text) and w.winfo_ismapped())
        box.yview("25.0")
        self.root.update()
        anchor=box.get("@0,0","@0,0 lineend")
        self.assertGreater(box.yview()[0],0)
        self.assertNotEqual(anchor,box.get("1.0","1.end"))
        self.db.log("newest line")
        self.navigate("概览")
        self.navigate("运行记录")
        self.assertEqual(box.get("@0,0","@0,0 lineend"),anchor)
        widget_with_text(box.master.master,"回到最新").invoke()
        self.root.update()
        self.assertEqual(box.yview()[0],0)
        self.assertIn("newest line",box.get("1.0","1.end"))


if __name__=="__main__":
    unittest.main()
