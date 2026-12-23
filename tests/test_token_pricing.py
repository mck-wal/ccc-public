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
        win = next(w for w in walk(root) if isinstance(w, tk.Toplevel) and hasattr(w, "_price_details"))
        view = win._price_details
        self.assertEqual(tuple(view.tree.item("0", "values")), (y["model"], "US$0.25", "1 / 1 轮"))
        self.assertIn("不是实际账单", " ".join(w["text"] for w in walk(win) if isinstance(w,tk.Label)))
        view.inspect.invoke()
        visible = "\n".join(w["text"] for w in walk(view.selected_body) if isinstance(w,tk.Label))
        self.assertIn("借用 gpt-6.2-sol", visible)
        self.assertIn("US$2 / 百万 Token", visible)

    def test_price_dialog_wheel_does_not_scroll_underlying_page(self):
        from types import SimpleNamespace
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        page = cards_ui._CardsPage(root, Mock())
        page.price_details_button.invoke()
        win = next(w for w in page.page.winfo_children() if isinstance(w, tk.Toplevel))
        tree = win._price_details.tree
        outer = Mock(wraps=page.form_view)
        page.form_view = outer
        for widget in (tree, win, tree.master):
            self.assertIsNone(page._mousewheel(SimpleNamespace(widget=widget, delta=-120)))
        outer.scroll_wheel.assert_not_called()
        self.assertEqual(page._mousewheel(SimpleNamespace(widget=page.page, delta=-120)), "break")
        outer.scroll_wheel.assert_called_once()

    def test_web_uses_explicit_comparables_not_arbitrary_aliases(self):
        records = [row(str(i), m) for i, m in enumerate(p.WEB_REFERENCE)]
        summary, models, why = p.summarize_prices(records)
        self.assertEqual((summary.known, summary.reference_turns), (4, 4))
        self.assertFalse(why)
        for r in records:
            exact = {**r, "model": p.WEB_REFERENCE[r["model"]]}
            self.assertEqual(p.price_row(r), p.price_row(exact))
            self.assertEqual(models[r["model"]].reference_turns, 1)

class ConversationPriceTests(unittest.TestCase):
    def test_whole_session_keeps_account_scope_and_does_not_merge_titles(self):
        from ccc.account_stats import select_usage
        base=dict(row("a"),thread_id="first",title="同标题",account_key="owner")
        old=dict(row("b"),thread_id="first",title="同标题",account_key="owner")
        unknown=dict(row("c",model="unknown"),thread_id="child",account_key="owner")
        other=dict(row("d"),thread_id="different",title="同标题",account_key="owner")
        foreign=dict(row("e"),thread_id="first",account_key="other")
        selected=select_usage([base,old,dict(old),unknown,other,foreign],"owner")
        grouped=cards_ui.group_sessions([base],{},False)[0]
        i=cards_ui.conversation_price_index(selected,{"child":"first"},True)
        label,report,subtotal=cards_ui._conversation_price_summary(grouped,i)
        self.assertIn("整段会话",label)
        self.assertEqual((report[0].seen,report[0].known,report[0].label),(3,2,"US$2.02（部分）"))
        self.assertEqual(subtotal[0].label,"US$1.01")
        self.assertEqual(i["thread:different"][0].label,"US$1.01")
        separate=cards_ui.conversation_price_index(selected,{"child":"first"},False)
        self.assertEqual(separate["thread:first"][0].seen,2)
        self.assertEqual(separate["thread:child"][0].label,"未估价")

    def test_legacy_no_id_never_uses_a_title_or_generated_key_to_guess_totals(self):
        raw=dict(row("a"),thread_id="")
        group=cards_ui.group_sessions([raw])[0]
        label,report,subtotal=cards_ui._conversation_price_summary(
            group,{group["key"]:p.summarize_prices([raw,raw])})
        self.assertIn("旧记录",label)
        self.assertEqual(report[0].label,"US$1.01")
        self.assertIsNone(subtotal)

    def test_round_details_show_whole_conversation_cost_and_short_tier_breakdown(self):
        root=tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        page=cards_ui._CardsPage(root,Mock())
        first=dict(row("a"),thread_id="thread")
        old=dict(row("b",model="unknown"),thread_id="thread")
        page.rows=[first,old]
        session=cards_ui.group_sessions([first])[0]
        scene=page.session_scene
        scene.set_data([session],expanded={session["key"]},price_for=page._price_for_conversation)
        scene.paint(0,1200,scene.measure(1200))
        panel=page.page
        def text(widget):
            for child in widget.winfo_children():
                if isinstance(child,tk.Label):
                    yield child.cget("text")
                yield from text(child)
        rendered="\n".join(page.scroll.itemcget(i,"text") for i in page.scroll.find_withtag(scene.tag)
                           if page.scroll.type(i)=="text")
        self.assertIn("整段会话 · API 参考费用  US$1.01（部分）",rendered)
        self.assertIn("筛选内 US$1.01",rendered)
        self.assertIn("已估 1/2 轮",rendered)
        self.assertNotIn("非实际账单",rendered)  # moved into the estimate help
        from tkinter import ttk
        def walk(widget):
            for child in widget.winfo_children():
                yield child
                yield from walk(child)
        target=next(tag for tag,(action,key,payload,text_) in scene._actions.items() if action=="price")
        scene._activate(target)
        win = next(w for w in walk(panel) if isinstance(w,tk.Toplevel))
        details = "\n".join(text(win))
        self.assertIn("按短档拆分 · 非缓存输入\nUS$0.60",details)
        self.assertIn("无对应公开 API 价",details)
