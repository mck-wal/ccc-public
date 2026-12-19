import tkinter as tk
from tkinter import ttk
import unittest

from ccc.wheel_guard import install, register_scroll_area


class WheelGuardTkTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: " + str(exc))
        self.addCleanup(self.root.destroy)
        self.root.geometry("430x335+20+20")
        install(self.root)

    def wheel(self, widget, delta=-120, event="<MouseWheel>"):
        opts = {"delta": delta} if "MouseWheel" in event else {}
        widget.event_generate(event, **opts)
        self.root.update()

    def test_unfocused_late_created_selectors_and_modals_keep_their_values(self):
        dialog = tk.Toplevel(self.root)
        dialog.geometry("280x170+60+60")
        combo = ttk.Combobox(dialog, values=("one", "two", "three"), state="readonly")
        combo.current(1)
        combo.pack()
        spin_value = tk.StringVar(dialog, "10")
        spin = ttk.Spinbox(dialog, from_=1, to=20, textvariable=spin_value)
        spin.pack()
        other = ttk.Entry(dialog)
        other.pack()
        self.root.update()
        other.focus_force()
        self.root.update()
        self.assertIs(other.focus_get(), other)
        changes = []
        combo.bind("<<ComboboxSelected>>", lambda _event: changes.append(True))
        spin_value.trace_add("write", lambda *_args: changes.append(True))
        for widget in (combo, spin):
            for event in ("<MouseWheel>", "<Alt-MouseWheel>", "<Shift-MouseWheel>",
                          "<Button-4>", "<Button-5>"):
                self.wheel(widget, event=event)
        self.assertEqual((combo.get(), spin.get(), changes), ("two", "10", []))

        combo.focus_force()
        self.root.update()
        self.wheel(combo)
        self.assertEqual(combo.get(),"two")
        combo.event_generate("<KeyPress-Down>")
        self.root.update()
        popdown = self.root.tk.call("ttk::combobox::PopdownWindow", combo)
        self.assertEqual(self.root.tk.call("winfo", "ismapped", popdown), 1)
        self.root.tk.call("ttk::combobox::Unpost", combo)

    def test_closed_selector_wheel_scrolls_associated_or_ancestor_canvas(self):
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True)
        canvas = tk.Canvas(outer, height=100, width=230, scrollregion=(0, 0, 230, 1000),
                           yscrollincrement=6)
        scrollbar = ttk.Scrollbar(outer, command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack()
        frame = ttk.Frame(canvas)
        canvas.create_window(0, 0, window=frame, anchor="nw")
        descendant = ttk.Combobox(frame, values=("first", "second"))
        descendant.current(0)
        descendant.pack()
        sibling = ttk.Combobox(outer, values=("first", "second"))
        sibling.current(0)
        sibling.pack()
        routed=[]
        register_scroll_area(outer, lambda event: routed.append((event.widget, event.delta)))
        self.root.update()
        self.wheel(descendant, -60)
        self.assertEqual(canvas.yview()[0], 0)
        self.wheel(descendant, -60)
        self.assertGreater(canvas.yview()[0], 0)
        self.wheel(sibling)
        self.assertEqual(routed, [(sibling, -120)])
        self.assertEqual((descendant.get(),sibling.get()), ("first", "first"))

    def test_explicit_tree_view_route_only_scrolls_when_enabled(self):
        frame = ttk.Frame(self.root)
        frame.pack()
        closed = ttk.Combobox(frame, values=("one", "two"))
        closed.current(0)
        closed.pack()
        tree = ttk.Treeview(self.root, height=5)
        tree.pack()
        for i in range(30):
            tree.insert("", "end", text=str(i))
        enabled = [False]
        register_scroll_area(frame, tree, enabled=lambda: enabled[0])
        self.root.update()
        self.wheel(closed)
        self.assertEqual(tree.yview()[0], 0)
        enabled[0] = True
        self.wheel(closed)
        self.assertGreater(tree.yview()[0], 0)
        self.assertEqual(closed.get(), "one")

    def test_open_combobox_listbox_retains_native_wheel(self):
        combo = ttk.Combobox(self.root, height=5, values=tuple(str(i) for i in range(40)))
        combo.current(0)
        combo.pack()
        self.root.update()
        self.root.tk.call("ttk::combobox::Post", combo)
        self.root.update()
        popdown = self.root.tk.call("ttk::combobox::PopdownWindow", combo)
        listing = popdown + ".f.l"
        self.assertEqual(self.root.tk.call("winfo", "ismapped", listing), 1)
        try:
            first = self.root.tk.call(listing, "yview")[0]
            self.root.tk.call("event", "generate", listing, "<MouseWheel>", "-delta", -120)
            self.root.update()
            self.assertGreater(self.root.tk.call(listing, "yview")[0], first)
            self.assertEqual(combo.get(), "0")
        finally:
            self.root.tk.call("ttk::combobox::Unpost", combo)


class WheelGuardCccTests(unittest.TestCase):
    def test_protection_is_installed_by_real_task_and_appointment_entry_points(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from ccc import ui
        from ccc.store import Store
        from tests.test_appointment_ui import walk, widget_with_text

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: " + str(exc))
        def close_root():
            for callback in root.tk.call("after", "info"):
                root.after_cancel(callback)
            root.destroy()
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "test.sqlite3")
            try:
                store.set(account="sample", appointment_default_cwd=directory,
                          catalog={"gpt-wheel-test":["low"], "gpt-wheel-other":["high"]},catalog_account="sample")
                ui.build(root, store, lambda *_:None, lambda:False, lambda _enabled:None, lambda:None)
                root.update()
                widget_with_text(root, "任务中心", (tk.Button, ttk.Button)).invoke()
                root.update()
                status = next(w for w in walk(root) if isinstance(w, ttk.Combobox)
                              and w.winfo_ismapped() and "已取消" in w.cget("values"))
                old_status = status.get()
                status.event_generate("<MouseWheel>", delta=-120)
                root.update()
                self.assertEqual(status.get(), old_status)

                widget_with_text(root, "＋ 预约新对话").invoke()
                root.update()
                dialog = next(w for w in walk(root)
                              if isinstance(w, tk.Toplevel) and w.title()=="预约新对话")
                model = next(w for w in walk(dialog) if isinstance(w, ttk.Combobox)
                             and "gpt-wheel-test" in w.cget("values"))
                old_model = model.get()
                model.event_generate("<MouseWheel>", delta=-120)
                root.update()
                self.assertEqual(model.get(), old_model)
            finally:
                close_root()
                store.close()
