import csv
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import Mock
from ccc import cards_ui, token_pricing as p, usage_csv


def row(turn="a", model="gpt-6.3-astra", inp=100_000, cached=25_000, output=10_000):
    return {"turn": turn, "thread_id": turn, "ts": int(time.time()), "title": turn, "role": "普通对话",
            "model": model, "input": inp, "cached": cached, "output": output, "reasoning": output // 2,
            "total": inp + output}


class PricingTest(unittest.TestCase):
    def test_known_exact_components_and_reasoning_is_subset(self):
        parts, reason = p.price_row(row())
        self.assertIsNone(reason)
        self.assertEqual(parts, (600_000_000, 10_000_000, 400_000_000))
        r = p.summarize_prices([row()])[0]
        self.assertEqual((r.label, r.exact_tier), ("US$1.01", "US$1.01"))

    def test_cached_subset_counts_towards_threshold_but_output_does_not(self):
        a = row(inp=272_000, cached=272_000, output=99_000)
        b = row(inp=272_001, cached=272_001, output=99_000)
        r, *_ = p.summarize_prices([a, b])
        self.assertEqual((r.known, r.uncertain_turns), (2, 1))
        self.assertEqual(r.exact_tier, p.summarize_prices([a])[0].label)
        self.assertEqual(r.tier_extra, 272_001 * 400 + 99_000 * 20_000)
        self.assertEqual(r.uncertain_tokens, b["total"])
        self.assertIn("至", r.label)

    def test_large_sum_does_not_reclassify_individual_rows(self):
        r, *_ = p.summarize_prices([row(str(k)) for k in range(20)])
        self.assertGreater(r.tokens, 272_000)
        self.assertEqual((r.label, r.uncertain_turns), ("US$20.20", 0))

    def test_no_guess_for_unapproved_alias_third_party_and_invalid_counts(self):
        bad = [row(model="chatgpt-web/gpt-9.2-sol"), row(model="vendor/gpt-6.2-sol"), row(model="gpt-6.2-solish"),
               {**row(), "cached": True}, {**row(), "cached": 100_001}, {**row(), "total": 50},
               {**row(), "reasoning": 20_000}]
        for item in bad:
            self.assertIsNone(p.price_row(item)[0])
        r, models, why = p.summarize_prices([row(), *bad])
        self.assertEqual((r.known, r.seen, r.label), (1, 8, "US$1.01（部分）"))
        self.assertEqual(r.known_tokens, 110_000)
        self.assertEqual(sum(why.values()), 7)
        self.assertEqual(len(models), 4)

    def test_unknown_empty_zero_and_subcent_are_distinct(self):
        unknown = p.summarize_prices([row(model="foo")])[0]
        empty = p.summarize_prices([])[0]
        zero = p.summarize_prices([row(inp=0,cached=0,output=0)])[0]
        tiny = p.summarize_prices([row(inp=1,cached=0,output=0)])[0]
        self.assertEqual([i.label for i in (unknown,empty,zero,tiny)],
                         ["未估价","无记录","US$0.00","< US$0.01"])

    def test_csv_does_not_turn_unpriced_into_zero_or_round_before_sum(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"usage.csv"
            usage_csv.export(path,[row(), row(model="foo"), row(inp=400_000), row(inp=1,cached=0,output=0)],[])
            with path.open(encoding="utf-8-sig", newline="") as f:
                items = list(csv.reader(f))[1:]
        self.assertEqual(items[0][-4:-2], ["1.010000000","1.010000000"])
        self.assertEqual(items[1][-4:-2], ["",""])
        self.assertNotEqual(items[2][-4], items[2][-3])
        self.assertEqual(items[3][-4], "0.000008000")

    def test_main_dashboard_filters_and_visible_details(self):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        page = cards_ui._CardsPage(root, Mock())
        x, y = row(), row("b", "chatgpt-web/gpt-6.2-sol")
        page.rows = [x, y, dict(x)]
        page.render()
        self.assertEqual(page.price_value.get(), "US$1.26")
        self.assertEqual(page.price_help_button.cget("text"), "?")
        self.assertEqual(page.price_help_button.cget("command"),"")
        page.price_help_button.ccc_help._show()
        self.assertIn("不是订阅账单", page.price_help_button.ccc_help._popup_label.cget("text"))
        self.assertEqual(page.price_help_button.ccc_help._popup.state(),"normal")
        page.price_help_button.ccc_help.dismiss()
        page.model_var.set(y["model"])
        self.assertFalse(hasattr(page, "price_note"))
        self.assertEqual(page.price_value.get(), "US$0.25")
        page.price_details_button.invoke()
        root.update_idletasks()
        def walk(widget):
            for w in widget.winfo_children():
                yield w
                yield from walk(w)
        dialogs = [w for w in walk(root) if isinstance(w,tk.Text)]
        result = next(w.get("1.0", "end") for w in dialogs if "计价依据" in w.get("1.0", "end"))
        self.assertIn("chatgpt-web/gpt-6.2-sol", result)
        self.assertIn("借用 gpt-6.2-sol", result)
        self.assertIn("不是实付账单", result)

    def test_price_dialog_wheel_does_not_scroll_underlying_page(self):
        from types import SimpleNamespace
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        page = cards_ui._CardsPage(root, Mock())
        page.price_details_button.invoke()
        win = next(w for w in page.page.winfo_children() if isinstance(w, tk.Toplevel))
        text = next(w for holder in win.winfo_children() for w in holder.winfo_children()
                    if isinstance(w, tk.Text))
        outer = Mock(wraps=page.form_view)
        page.form_view = outer
        for widget in (text, win, text.master):
            self.assertIsNone(page._mousewheel(SimpleNamespace(widget=widget, delta=-120)))
        outer.scroll_units.assert_not_called()
        self.assertEqual(page._mousewheel(SimpleNamespace(widget=page.page, delta=-120)), "break")
        outer.scroll_units.assert_called_once()

    def test_web_uses_explicit_comparables_not_arbitrary_aliases(self):
        records = [row(str(i), m) for i, m in enumerate(p.WEB_REFERENCE)]
        summary, models, why = p.summarize_prices(records)
        self.assertEqual((summary.known, summary.reference_turns), (4, 4))
        self.assertFalse(why)
        for r in records:
            exact = {**r, "model": p.WEB_REFERENCE[r["model"]]}
            self.assertEqual(p.price_row(r), p.price_row(exact))
            self.assertEqual(models[r["model"]].reference_turns, 1)
