"""Regression checks for legible dense dark-theme views on Windows."""
import os
import unittest
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from ccc import dashboard, typography
from ccc.run_log_ui import RunLog


def luminance(hex_color):
    rgb = [int(hex_color[i:i+2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [x / 12.92 if x < .04045 else ((x + .055) / 1.055) ** 2.4 for x in rgb]
    return .2126*r + .7152*g + .0722*b


class TypographyContract(unittest.TestCase):
    def test_essential_text_keeps_contrast_on_all_neutral_surfaces(self):
        for ink in (typography.PRIMARY_INK, typography.SECONDARY_INK,
                    typography.LABEL_INK, typography.TIME_INK):
            for bg in (dashboard.BG, dashboard.PANEL, dashboard.RAIL, "#20272e"):
                self.assertGreaterEqual((luminance(ink)+.05) / (luminance(bg)+.05), 7,
                                        (ink,bg))

    def test_roles_have_readable_floor_without_flattening_the_hierarchy(self):
        role = typography.font
        for name in ("caption", "body", "label", "table", "section", "axis", "value", "title"):
            self.assertGreaterEqual(role(name)[1], 10)
        self.assertLess(role("caption")[1], role("section")[1])
        self.assertLess(role("section")[1], role("value")[1])
        self.assertNotEqual(role("label")[2], role("caption")[2])

    @unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI") == "1", "requires private desktop")
    def test_live_table_headers_and_timestamps_at_scaled_dpi(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        scaling = float(root.tk.call("tk", "scaling"))
        try:
            root.tk.call("tk", "scaling", 1.75)
            dashboard.theme(root, root.winfo_fpixels("1i")/96)
            style=ttk.Style(root)
            heading = tkfont.Font(root=root, font=style.lookup("Treeview.Heading","font"))
            row = tkfont.Font(root=root, font=style.lookup("Treeview", "font"))
            self.assertGreaterEqual(heading.actual("size"), 10)
            self.assertEqual(heading.actual("weight"), "bold")
            self.assertGreaterEqual(int(style.lookup("Treeview", "rowheight")), row.metrics("linespace")+4)
            log=RunLog(root)
            self.assertEqual(log.view.tag_cget("log-time","foreground"), typography.TIME_INK)
            timestamp=tkfont.Font(root=root,font=log.view.tag_cget("log-time","font"))
            self.assertGreaterEqual(timestamp.actual("size"), 10)
        finally:
            root.tk.call("tk", "scaling", scaling)
