import tkinter as tk
import unittest

from ccc.dashboard import BLUE, RAIL, SOFT, Navigation


class NavigationHighlightTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk is unavailable: {exc}")
        self.root.geometry("1460x973")
        self.root.withdraw()
        self.nav = Navigation(self.root, 1.0, lambda *_args: None)
        self.pages = [
            self.nav.page(name)
            for name in ("概览", "用量统计", "自动开启用量", "额度历史", "任务中心")
        ]
        self.root.update_idletasks()

    def tearDown(self):
        root = getattr(self, "root", None)
        if root is not None:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def assert_only_selected(self, page):
        selected = [
            item for item, button in self.nav.items.items()
            if button.cget("bg") == Navigation.SELECTED_BG
        ]
        self.assertEqual(selected, [page])
        self.assertEqual(self.nav.items[page].cget("fg"), BLUE)
        for item, button in self.nav.items.items():
            self.assertEqual(button.cget("activebackground"), button.cget("bg"))
            if item is not page and item is not self.nav.hovered:
                self.assertEqual(button.cget("bg"), RAIL)
                self.assertEqual(button.cget("fg"), SOFT)

    def test_rapid_switching_leaves_only_latest_page_selected(self):
        for page in (self.pages[0], self.pages[4], self.pages[1],
                     self.pages[3], self.pages[2], self.pages[0]):
            self.nav.select(page)
            self.root.update_idletasks()
            self.assert_only_selected(page)

    def test_hover_is_weaker_and_clears_on_leave(self):
        selected, hovered = self.pages[0], self.pages[1]
        button = self.nav.items[hovered]
        self.assertTrue(button.bind("<Enter>"))
        self.assertTrue(button.bind("<Leave>"))
        self.nav.select(selected)
        self.nav._hover(hovered, True)
        self.root.update_idletasks()
        self.assert_only_selected(selected)
        self.assertEqual(button.cget("bg"), Navigation.HOVER_BG)
        self.assertNotEqual(button.cget("bg"), Navigation.SELECTED_BG)
        self.nav._hover(hovered, False)
        self.root.update_idletasks()
        self.assertEqual(button.cget("bg"), RAIL)
        self.assert_only_selected(selected)

    def test_programmatic_switch_while_pointer_remains_over_old_item(self):
        old, new = self.pages[0], self.pages[4]
        self.nav.select(old)
        self.nav._hover(old, True)
        self.nav.select(new)
        self.root.update_idletasks()
        self.assert_only_selected(new)
        self.assertEqual(self.nav.items[old].cget("bg"), Navigation.HOVER_BG)
        self.nav._hover(old, False)
        self.assertEqual(self.nav.items[old].cget("bg"), RAIL)
        self.assert_only_selected(new)

    def test_icons_keep_abbreviated_labels_and_full_heading(self):
        for page,button in self.nav.items.items():
            self.assertTrue(str(button.cget("image")))
            self.assertEqual("left",str(button.cget("compound")))
            self.nav.select(page)
            self.assertEqual(self.nav.heading.cget("text"),self.nav.titles[page])
            self.assertEqual(self.nav.indicators[page].cget("bg"),BLUE)
        self.assertNotEqual(self.nav.items[self.pages[2]].cget("text"),self.nav.titles[self.pages[2]])

    def test_keyboard_focusable_button_invokes_navigation(self):
        target = self.pages[2]
        button = self.nav.items[target]
        self.assertEqual(str(button.cget("takefocus")), "1")
        space_binding = self.root.bind_class("Button", "<KeyPress-space>")
        self.assertIn("tk::ButtonInvoke", space_binding)
        self.nav.select(self.pages[0])
        button.invoke()
        self.root.update_idletasks()
        self.assert_only_selected(target)

    def test_notebook_subpage_keeps_only_its_navigation_group_selected(self):
        group = self.nav.page("更多工具", group=True)
        first = self.nav.subpage(group, "统计与导出")
        second = self.nav.subpage(group, "项目")
        self.nav.select(first)
        self.root.update()
        self.assert_only_selected(group)
        group.select(second)
        self.root.update()
        self.assert_only_selected(group)
        self.nav.select(self.pages[4])
        self.root.update_idletasks()
        self.assert_only_selected(self.pages[4])


if __name__ == "__main__":
    unittest.main()
