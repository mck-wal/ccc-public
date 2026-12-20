"""Native editor: paste a real thread ID, validate and register only once."""
import time
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import Mock

from ccc.original_appointment_ui import _default_due, show
from tests.test_appointment_ui import walk, widget_with_text


class OriginalAppointmentUITests(TestCase):
    def test_default_uses_later_blocked_window_and_rejects_mismatched_pool(self):
        store=Mock()
        state={"account":"example","pool":"codex","last_probe":99,"quota":{"account":"example","pool":"codex",
                "five_used":100,"week_used":100,"five_reset":800,"week_reset":900}}
        store.get.side_effect=state.get
        self.assertEqual(_default_due(store,100),900)
        state["quota"]["pool"]="different"
        self.assertIsNone(_default_due(store,100))

    def test_paste_link_prompt_and_single_save_from_actual_editor(self):
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        store=Mock()
        store.get.side_effect={"quota":{},"pool":"codex","account":"demo"}.get
        captured=[]
        saved=[]
        tid="00000000-0000-0000-0000-000000000001"
        def register(s, k, text, due, out):
            captured.append((s,k,text,due))
            out.put((46,""))
        dlg=show(root,store,saved.append,register=register)
        tk_widgets=list(walk(dlg))
        entries=[w for w in tk_widgets if isinstance(w,ttk.Entry)]
        self.assertEqual(len(entries),2)
        button=widget_with_text(dlg,"\u6838\u5bf9\u5e76\u9884\u7ea6")
        button.invoke()
        self.assertEqual(captured,[])
        entries[0].insert(0,"codex://threads/"+tid)
        next(w for w in tk_widgets if isinstance(w,tk.Text)).insert("1.0","Follow up once")
        t0=int(time.time())
        button.invoke()
        deadline=time.monotonic()+3
        while not saved and time.monotonic()<deadline:
            root.update()
            time.sleep(.015)
        self.assertEqual(saved,[46])
        self.assertEqual(captured[0][:3],(store,tid,"Follow up once"))
        self.assertGreaterEqual(captured[0][3],t0)
        self.assertFalse(dlg.winfo_exists())
