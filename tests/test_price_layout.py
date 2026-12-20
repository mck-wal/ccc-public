"""Real Tk acceptance for price columns, partial coverage, and constrained windows."""
import tkinter as tk
import unittest
from unittest.mock import patch

from ccc import price_details_ui as ui, token_pricing as prices


def row(model, tokens=20):
    return dict(model=model, input=tokens, cached=0, output=0, reasoning=0, total=tokens)


def all_children(root):
    for child in root.winfo_children():
        yield child
        yield from all_children(child)


class PriceLayout(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.geometry("640x450+20+20")
        self.addCleanup(self.root.destroy)
        self.root.update()

    def open(self, rows):
        return ui.open_price_details(self.root, prices.summarize_prices(rows))._price_details

    def test_empty_unpriced_zero_subcent_partial_are_not_the_same(self):
        for inp, answer in (([], "无记录"), ([row("unknown")], "未估价"),
                            ([row("gpt-6.3-astra",0)], "US$0.00"), ([row("gpt-6.3-astra",1)], "< US$0.01"),
                            ([row("unknown"),row("gpt-6.3-astra",1)], "< US$0.01（部分）")):
            view = self.open(inp)
            self.assertEqual(view.headline["text"], answer)
            self.assertEqual(len(view.tree.get_children()), len(set(r["model"] for r in inp)))
            self.assertEqual("disabled" in view.inspect.state(), not inp)
            view.win.destroy()

    def test_wide_and_narrow_distinct_amount_coverage_cells_many_models_and_dpi(self):
        self.root.tk.call("tk","scaling",1.75)
        rows = [row("chatgpt-web/gpt-6.2-sol", 900_000), row("gpt-6.3-astra", 100_000_000),
                *[row("very-long-vendor-name/"+"x"*60+str(i)) for i in range(50)]]
        with patch("ccc.dialog_position.monitor_work_area",return_value=(0,0,530,440)):
            view = self.open(rows)
        self.root.update()
        tree = view.tree
        self.assertLess(view.win.winfo_width(), 530)
        self.assertTrue(view.headline.winfo_viewable())
        def txt(container):
            return "\n".join(w["text"] for w in all_children(container) if isinstance(w,tk.Label))
        self.assertIn("不是实际账单", txt(view.win))
        self.assertIn("未估价 · 50", view.book.tab(2,"text"))
        self.assertEqual(len(tree.get_children()),52)
        self.assertLess(tree.yview()[1],1)
        tree.yview_moveto(1)
        self.root.update()
        self.assertGreater(tree.yview()[0],0)
        for size in ("435x370","850x550"):
            view.win.geometry(size)
            self.root.update()
            tree.see("0")
            self.root.update()
            boxes = [tree.bbox("0", col) for col in ("model","amount","covered")]
            self.assertTrue(all(boxes), boxes)
            for a,b in zip(boxes,boxes[1:]):
                self.assertLessEqual(a[0]+a[2], b[0])
            self.assertIn("至",tree.item("0","values")[1])
            close = next(w for w in all_children(view.win) if isinstance(w,ui.ttk.Button) and w["text"]=="关闭")
            self.assertLessEqual(close.winfo_rooty()+close.winfo_height(),view.win.winfo_rooty()+view.win.winfo_height())
        web_id = next(i for i in tree.get_children() if tree.item(i,"values")[0].startswith("chatgpt-web"))
        tree.selection_set(web_id)
        view.inspect.invoke()
        self.root.update()
        self.assertIn("借用 gpt-6.2-sol",txt(view.selected_body))
        view.book.select(view.listing)
        unknown_id = tree.get_children()[-1]
        tree.selection_set(unknown_id)
        view.inspect.invoke()
        self.root.update()
        self.assertIn(tree.item(unknown_id,"values")[0],txt(view.selected_body))
        self.assertIn("无对应公开 API 价",txt(view.selected_body))
        self.assertEqual(len(view.book.tabs()),4)

    def test_turn_grid_reflows_instead_of_clipping_neighbors(self):
        self.root.geometry("360x475")
        frame = ui.tk.Frame(self.root, bg=ui.BG)
        frame.pack(fill="x")
        grid = ui.metric_grid(frame,[("非缓存输入","3.12亿"),("缓存读取","15.2亿"),("API 参考费用","US$1,019.91 至 US$1,933.23"),("首 Token","2 秒")])
        for size in ("360x475","920x475"):
            self.root.geometry(size)
            self.root.update()
            cells = grid.winfo_children()
            self.assertTrue(all(w.winfo_viewable() for w in cells))
            if size.startswith("360"):
                self.assertNotEqual(cells[0].grid_info()["row"],cells[-1].grid_info()["row"])
            else:
                self.assertEqual(cells[0].grid_info()["row"],cells[-1].grid_info()["row"])
            self.assertLessEqual(max(w.winfo_x()+w.winfo_width() for w in cells),grid.winfo_width())
