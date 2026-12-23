"""Native Tk: related data stays grouped and affected tables signal states."""
import tkinter as tk
from tkinter import ttk
from unittest import TestCase
from unittest.mock import Mock, patch

from ccc import context_ui, follow_ui, projects_ui
from ccc.dashboard import theme
from ccc.store import Store
from ccc.ui_style import AUX_TABLE_TONES
from tests.test_appointment_ui import walk


class ToolLayoutTests(TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.root.geometry("950x380")
        theme(self.root,1)

    def table(self):
        self.root.update()
        return next(w for w in walk(self.root) if isinstance(w,ttk.Treeview))

    def test_context_estimate_tokens_and_capacity_are_distinct_columns(self):
        store=Mock()
        store.context_rows.return_value=[dict(thread_id="fixture-1",title="Example",
            model="demo",used=312_000_000,window=350_000_000,truncated=False,
            compactions=2,ts=1_800_000_000),dict(thread_id="demo-2",title="Unknown",
            model="demo",used=None,window=None,truncated=False,compactions=0,ts=None)]
        _refresh=context_ui.build(self.root,store,Mock())
        table=self.table()
        self.assertEqual(table.set("fixture-1","ratio"),"89.1%")
        self.assertEqual(table.set("fixture-1","used"),"3.12\u4ebf")
        self.assertEqual(table.set("fixture-1","capacity"),"3.5\u4ebf")
        self.assertEqual(table.item("fixture-1","tags"),("aux-attention-0",))
        self.assertEqual(table.item("demo-2","tags"),("aux-neutral-1",))
        self.assertTrue(table.cget("xscrollcommand"))
        self.assertEqual(str(table.column("compactions","anchor")),"center")
        item=table.bbox("fixture-1","used")
        self.assertTrue(item)
        self.assertGreater(item[2],len(table.set("fixture-1","used"))*7)

    def test_project_attention_wins_over_active_and_done_group_is_distinct(self):
        store=Store(":memory:")
        self.addCleanup(store.close)
        store.set(account="personal")
        with store.db:
            store.db.executemany("insert into jobs(account,folder,state) values(?,?,?)",[
                ("personal","A","running"),("personal","A","check"),
                ("personal","B","done"),("personal","C","pause"),
                ("company","B","check"),("company","D","running")])
        refresh=projects_ui.build(self.root,store,Mock())
        table=self.table()
        self.assertEqual(table.item("folder:A","tags"),("aux-attention-0",))
        self.assertEqual(table.set("folder:A","check"),"1")
        self.assertEqual(table.item("folder:B","tags"),("aux-done-1",))
        self.assertEqual(table.item("folder:C","tags"),("aux-neutral-0",))
        self.assertEqual(str(table.tag_configure("aux-attention-0","foreground")),AUX_TABLE_TONES["attention"][0])
        self.assertFalse(table.exists("folder:D"))
        store.set(account="company")
        refresh()
        self.assertEqual(table.get_children(),("folder:B","folder:D"))
        self.assertEqual(table.set("folder:B","check"),"1")
        self.assertEqual(table.set("folder:B","done"),"0")

    def test_tracking_only_colors_known_severity_without_changing_messages(self):
        with patch("ccc.follow_ui.view",return_value=[
            dict(tid="A",model="demo",state="\u672c\u6b21\u8bfb\u53d6\u5931\u8d25",ts=0),
            dict(tid="B",model="demo",state="\u68c0\u6d4b\u5230\u8f6e\u6b21\u7ed3\u675f\u8bb0\u5f55",ts=1),
            dict(tid="C",model="demo",state="\u68c0\u6d4b\u5230\u8f6e\u6b21\u5f00\u59cb\u8bb0\u5f55",ts=1),
        ]):
            follow_ui.build(self.root,Mock(),lambda:None)
        table=self.table()
        self.assertEqual(table.item("A","tags"),("aux-error-0",))
        self.assertEqual(table.item("B","tags"),("aux-done-1",))
        self.assertEqual(table.item("C","tags"),("aux-neutral-0",))
        self.assertEqual(table.set("C","state"),"\u68c0\u6d4b\u5230\u8f6e\u6b21\u5f00\u59cb\u8bb0\u5f55")
