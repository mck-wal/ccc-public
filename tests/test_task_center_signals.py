"""Exercise task-center navigation, real filter controls and status visibility."""
import tempfile
from pathlib import Path
import tkinter as tk
from tkinter import ttk
import unittest

from ccc import ui
from ccc.store import STATES, Store
from ccc.task_display import TASK_TONES, task_badge, task_matches, task_tone
from tests.test_appointment_ui import walk, widget_with_text


class Semantics(unittest.TestCase):
    def test_groups_cover_every_state_without_claiming_all_stops_succeeded(self):
        for state in STATES:
            row={"state":state,"note":""}
            group=TASK_TONES[task_tone(row)][0]
            self.assertTrue(task_matches(row,group))
            self.assertTrue(task_matches(row,STATES[state]))
            self.assertIn(STATES[state],task_badge(row))
        stopped={"state":"stop","note":"原会话已由外部接手，用户继续"}
        self.assertTrue(task_matches(stopped,"原会话已接手"))
        self.assertNotEqual(task_tone(stopped),"done")
        self.assertFalse(task_matches(stopped,"执行中"))

    def test_status_text_is_legible_against_its_row(self):
        def lum(hexcolor):
            rgb=[int(hexcolor[i:i+2],16)/255 for i in (1,3,5)]
            return sum(w*(x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)
                       for x,w in zip(rgb,(.2126,.7152,.0722)))
        for _group,_symbol,fg,bg in TASK_TONES.values():
            self.assertGreaterEqual((lum(fg)+.05)/(lum(bg)+.05),4.5)


class NativeTaskCenter(unittest.TestCase):
    def test_actual_page_scopes_counts_filters_and_preserves_explicit_state(self):
        try: root=tk.Tk()
        except tk.TclError as exc: self.skipTest(str(exc))
        with tempfile.TemporaryDirectory() as tmp:
            db=Store(Path(tmp)/"test.sqlite")
            try:
                db.set(account="example",appointment_default_cwd=tmp)
                ids=[]
                for title,state in (("A","wait"),("B","running"),("C","sending"),("D","check"),("E","cancel")):
                    jid=db.add(title,"fixture",tmp,"","",account="example")
                    with db.lock,db.db:
                        db.db.execute("update jobs set state=?, note=? where id=?",
                                      (state,"接收结果未知" if state=="check" else "",jid))
                    ids.append(str(jid))
                ui.build(root,db,lambda *_:None,lambda:False,lambda _on:None,lambda:None)
                root.update()
                widget_with_text(root,"任务中心",(tk.Button,)).invoke()
                root.update()
                tree=next(w for w in walk(root) if isinstance(w,ttk.Treeview) and w.exists(ids[0]) and w.winfo_ismapped())
                self.assertEqual(tuple(tree["displaycolumns"])[:2],("state","title"))
                self.assertIn("需核对",tree.set(ids[3],"state"))
                self.assertEqual(tree.item(ids[3],"tags"),("task-attention",))
                self.assertNotEqual(tree.tag_configure("task-active")["foreground"],
                                    tree.tag_configure("task-attention")["foreground"])
                def pick(text):
                    b=widget_with_text(tree.master,text,(tk.Button,))
                    self.assertTrue(b.winfo_ismapped())
                    # A mapped but obscured control still passes invoke(). Check the
                    # real Tk stacking order as well, so this cannot regress silently.
                    siblings=b.master.winfo_children()
                    self.assertGreater(siblings.index(b),siblings.index(b.grid_info()["in"]))
                    b.invoke()
                    root.update()
                pick("进行中  2")
                self.assertEqual(set(tree.get_children()),set(ids[1:3]))
                pick("需核对  1")
                self.assertEqual(tree.get_children(),(ids[3],))
                search=next(w for w in walk(tree.master) if type(w) is ttk.Entry)
                search.insert(0,"接收结果")
                root.update()
                pick("全部  1")
                self.assertEqual(tree.get_children(),(ids[3],))
                widget_with_text(tree.master,"清除筛选").invoke()
                root.update()
                self.assertEqual(set(tree.get_children()),set(ids))
                # At a narrower width no horizontal scrolling is needed for status or name.
                root.minsize(1,1)
                root.geometry("780x600")
                root.update()
                for col in ("state","title"):
                    x,_,w,_=tree.bbox(ids[0],col)
                    self.assertGreater(w,0)
                    self.assertLessEqual(x+w,tree.winfo_width())
            finally:
                for timer in root.tk.call("after","info"):
                    root.tk.call("after","cancel",timer)
                root.destroy()
                db.close()
