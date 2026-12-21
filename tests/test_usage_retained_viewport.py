"""Use the user's actual usage-page entry point. No production accounts or input."""
import os
import sys
import unittest
import tkinter as tk

from ccc.cards_ui import _CardsPage,group_sessions


@unittest.skipIf(sys.platform=="win32" and os.environ.get("CCC_ISOLATED_UI")!="1",
                 "use tests/run_windows_isolated.py on Windows")
class UsageRetainedViewport(unittest.TestCase):
    def fixture(self,width=1000,scale=None):
        root=tk.Tk()
        self.addCleanup(root.destroy)
        if scale:root.tk.call("tk","scaling",scale)
        root.geometry(f"{width}x660+25+25")
        page=_CardsPage(root,None)
        page._show_load_state("ready")
        root.update()
        rows=[dict(turn=f"turn-{i}",thread_id=f"session-{i}",
                   title=f"Session {i}",ts=1700000000+i,input=i+12,cached=3,
                   output=i+1,total=2*i+13,model="test")
              for i in range(350)]
        page.rows=rows
        page.sessions=group_sessions(rows,{})
        page._drawn_sessions=list(page.sessions)
        page._sync_scene();page.form_view.refresh()
        root.update()
        return root,page

    def test_large_doc_has_no_native_child_window_and_last_session_is_reachable(self):
        root,page=self.fixture()
        c,p=page.scroll,page.form_view
        self.assertEqual(c.winfo_children(),[])
        self.assertGreater(p.height,65535)
        header_y=page.controls.winfo_rooty()
        root.tk.call(p.bar.cget("command"),"moveto",1.)
        root.update()
        self.assertEqual(p.offset,p.height-p._viewport_height)
        self.assertTrue(any(i[1]=="session" and i[2]==page.sessions[-1]["key"]
                            for i in page.session_scene._rows if i[0] in page.session_scene._live))
        self.assertLess(len(c.find_all()),260)
        self.assertEqual(page.controls.winfo_rooty(),header_y)
        root.tk.call(p.bar.cget("command"),"moveto",0.)
        root.update()
        self.assertEqual(p.offset,0)

    def test_narrow_high_dpi_reflow_keeps_identifiable_turn_anchor(self):
        root,page=self.fixture(690,1.8)
        scene,p=page.session_scene,page.form_view
        key=page.sessions[200]["key"]
        page._session_action("toggle",key,None)
        p._apply(p.split+scene._rows[scene._positions[("turn",key,page.sessions[200]["rows"][0]["turn"])]][4]+8)
        start=p.capture_anchor()
        self.assertEqual(start[1][0][1],key)
        # Insert content before it: old scroll fraction/absolute pixel are now wrong.
        page._drawn_sessions=page._drawn_sessions[15:]
        page._sync_scene()
        p.refresh(anchor=start)
        self.assertEqual(p.capture_anchor()[1],start[1])
        # Folding from within the removed section falls back to its card.
        page._session_action("toggle",key,None)
        self.assertEqual(p.capture_anchor()[1][0],("session",key,""))
        self.assertEqual(page.scroll.winfo_children(),[])
