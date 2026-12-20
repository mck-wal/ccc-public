import tkinter as tk
import unittest
from datetime import datetime
from tkinter import messagebox, ttk
from unittest.mock import patch

from ccc.dashboard import theme
from ccc.rules_ui import _RulePicker, open_rules


ID = "12345678-1234-1234-1234-123456789abc"
ID1 = "11111111-1111-1111-1111-111111112222"
ID2 = "22222222-2222-2222-2222-111111112222"


class FakeStore:
    def __init__(self):
        self.values = {"only_listed": True, "allow_threads": [], "skip_threads": [ID],
                       "skip_models": ["gpt-retired"], "catalog": {"gpt-current": []},
                       "recovery": False}
        self.titles = {ID1: "同名会话", ID2: "同名会话"}
        self.saved = None

    def get(self, key):
        return self.values.get(key)

    def set(self, **values):
        self.saved = values
        self.values.update(values)

    def context_rows(self):
        return [{"thread_id": ID1, "title": "同名会话", "model": "gpt-alpha", "ts": 1700000000},
                {"thread_id": ID2, "title": "同名会话", "model": "gpt-beta", "ts": 1700000100}]


class RulesUiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        theme(self.root, 1.0)
        self.root.withdraw()
        self.store = FakeStore()
        self.window = open_rules(self.root, self.store, lambda: None)
        self.window.update_idletasks()

    def tearDown(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.root.destroy()

    def test_unmatched_existing_entries_remain_visible(self):
        # The notebook owns three independent pickers; an absent ID/model stays in its selected list.
        notebooks = [widget for widget in self.window.winfo_children() if isinstance(widget, ttk.Notebook)]
        self.assertEqual(len(notebooks), 1)
        tabs = [notebooks[0].nametowidget(notebooks[0].tabs()[i]) for i in range(3)]
        chosen = []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Treeview):
                    chosen.append(child)
                collect(child)
        for tab in tabs:
            collect(tab)
        labels = [(tree.item(iid, "text"), tree.item(iid, "tags"))
                  for tree in chosen for iid in tree.get_children()]
        self.assertTrue(any("未匹配索引" in label and ID in tags for label, tags in labels))
        self.assertTrue(all(ID not in label for label, _tags in labels))
        self.assertTrue(any("gpt-retired" in label for label in labels))

    def test_session_labels_are_compact_and_same_name_ids_stay_distinct(self):
        candidates = [{"id": row["thread_id"], **row} for row in self.store.context_rows()]
        picker = _RulePicker(self.window, kind="session", candidates=candidates,
                             selected=[], label="宽列格式回归")
        short_ids = []
        try:
            rows = {identifier: picker._label(identifier, pixel_width=400) for identifier in (ID1, ID2)}
            self.assertNotEqual(rows[ID1], rows[ID2])
            for identifier in (ID1, ID2):
                self.assertNotIn(identifier, rows[identifier])
                self.assertIn("同名会话", rows[identifier])
                self.assertIn("gpt-", rows[identifier])
                self.assertRegex(rows[identifier], r"\b\d{2}-\d{2}\b")
                short_id = rows[identifier].split("  ·  ")[-1]
                self.assertEqual(short_id, picker._short_id(identifier))
                self.assertLess(len(short_id), len(identifier))
                short_ids.append(short_id)
        finally:
            picker.frame.destroy()
        self.assertNotEqual(short_ids[0], short_ids[1])

    def test_pixel_fit_never_leaves_a_partial_date(self):
        candidate = {"id": ID1, "title": "平台迁移方案评审与下阶段资源排期",
                     "model": "gpt-6.2-sol", "ts": 1700000100}
        picker = _RulePicker(self.window, kind="session", candidates=[candidate],
                             selected=[], label="像素宽度回归")
        try:
            label = picker._label(ID1, pixel_width=280)
            expected_date = datetime.fromtimestamp(candidate["ts"]).strftime("%m-%d")
            self.assertIn(expected_date, label)
            self.assertNotIn("2023-", label)
            self.assertIn("…", label)
            self.assertTrue(label.endswith(ID1[-8:]))
            self.assertLessEqual(picker._label_font.measure(label), 258)
        finally:
            picker.frame.destroy()

    def test_date_survives_when_the_model_loses_its_space(self):
        candidate={"id":ID1,"title":"Long session title for this fixture",
                   "model":"gpt-6.3-astra-with-a-very-long-model-id","ts":1700000100}
        picker=_RulePicker(self.window,kind="session",candidates=[candidate],selected=[],label="Fixture")
        class WideFont:
            @staticmethod
            def measure(text):
                return 10*len(text)
        picker._label_font=WideFont()
        try:
            label=picker._label(ID1,pixel_width=280)
            self.assertIn(datetime.fromtimestamp(candidate["ts"]).strftime("%m-%d"),label)
            self.assertTrue(label.endswith(ID1[-8:]))
            self.assertIn("\u2026",label)
            self.assertLessEqual(picker._label_font.measure(label),258)
        finally:
            picker.frame.destroy()

    def test_search_and_paste_fields_show_clear_prompts(self):
        notebook = next(w for w in self.window.winfo_children() if isinstance(w, ttk.Notebook))
        sessions = notebook.nametowidget(notebook.tabs()[0])
        models = notebook.nametowidget(notebook.tabs()[1])
        entries = []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Entry):
                    entries.append(child)
                collect(child)
        collect(sessions)
        collect(models)
        self.assertTrue(any(entry.get().startswith("搜索会话") for entry in entries))
        self.assertIn("可粘贴会话链接或 ID", [entry.get() for entry in entries])
        self.assertIn("搜索模型", [entry.get() for entry in entries])
        self.assertTrue(any(entry.get().startswith("可粘贴模型名") for entry in entries))

    def test_save_keeps_complete_thread_ids(self):
        notebook = next(w for w in self.window.winfo_children() if isinstance(w, ttk.Notebook))
        tab = notebook.nametowidget(notebook.tabs()[0])
        trees, buttons = [], []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Treeview):
                    trees.append(child)
                if isinstance(child, ttk.Button):
                    buttons.append(child)
                collect(child)
        collect(tab)
        available = trees[0]
        available.selection_set(available.get_children())
        next(button for button in buttons if button.cget("text") == "加入选中项 →").invoke()
        save_buttons = []
        def collect_buttons(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button):
                    save_buttons.append(child)
                collect_buttons(child)
        collect_buttons(self.window)
        save = next(button for button in save_buttons if button.cget("text") == "保存")
        with patch.object(messagebox, "askokcancel", return_value=True):
            save.invoke()
        self.assertIn(ID1, self.store.saved["skip_threads"])
        self.assertIn(ID2, self.store.saved["skip_threads"])

    def test_empty_checked_allowlist_requires_confirmation_before_save(self):
        buttons = []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button):
                    buttons.append(child)
                collect(child)
        collect(self.window)
        save = next(button for button in buttons if button.cget("text") == "保存")
        with patch.object(messagebox, "askokcancel", return_value=False):
            save.invoke()
        self.assertIsNone(self.store.saved)

    def test_removing_rule_refreshes_impact_preview(self):
        notebook = next(w for w in self.window.winfo_children() if isinstance(w, ttk.Notebook))
        tab = notebook.nametowidget(notebook.tabs()[0])
        trees, buttons = [], []
        def collect(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Treeview):
                    trees.append(child)
                if isinstance(child, ttk.Button):
                    buttons.append(child)
                collect(child)
        collect(tab)
        chosen = next(tree for tree in trees if any(ID in tree.item(iid, "tags")
                                                     for iid in tree.get_children()))
        iid = next(iid for iid in chosen.get_children() if ID in chosen.item(iid, "tags"))
        chosen.selection_set(iid)
        impact = next(w for w in self.window.winfo_children()
                      if isinstance(w, ttk.Label) and w.cget("textvariable"))
        variable = impact.cget("textvariable")
        self.assertIn("排除 1 个会话", self.window.getvar(variable))
        next(button for button in buttons if button.cget("text") == "移除选中项").invoke()
        self.assertIn("排除 0 个会话", self.window.getvar(variable))

    def test_short_screen_minimum_keeps_resizing_available(self):
        self.window.destroy()
        with patch("ccc.dialog_position.monitor_work_area", return_value=(0, 0, 1200, 520)):
            self.window = open_rules(self.root, self.store, lambda: None)
        self.window.update_idletasks()
        width, height = map(int, self.window.minsize())
        self.assertEqual(width, 700)
        self.assertGreater(height, 0)
        self.assertLessEqual(height, 512)
        self.assertEqual(tuple(map(bool, self.window.resizable())), (True, True))


if __name__ == "__main__":
    unittest.main()
