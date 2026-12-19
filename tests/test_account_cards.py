import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from ccc import cards_ui as cards


class AccountCardsTests(unittest.TestCase):
    def test_account_choices_include_current_local_unknown_and_all(self):
        rows = [{"account_key": "b" * 16}, {"account_key": ""}]
        choices = cards._account_choice_pairs(rows, {"c" * 16}, "a" * 16)
        self.assertEqual([key for _label, key in choices],
                         ["a" * 16, "b" * 16, "c" * 16, "", "*"])
        self.assertTrue(choices[0][0].startswith("当前账号"))
        self.assertEqual(choices[-2][0], "未归属")
        self.assertEqual(choices[-1], ("本机全部", "*"))

    def test_account_share_ranking_is_machine_wide_and_sorted(self):
        rows = [
            {"account_key": "a" * 16, "total": 25},
            {"account_key": "b" * 16, "total": 75},
        ]
        ranked = cards._account_share_rows(rows, "a" * 16)
        self.assertEqual([item["total"] for item in ranked], [75, 25])
        self.assertEqual([item["share"] for item in ranked], [0.75, 0.25])
        self.assertIn("当前账号", ranked[1]["account_label"])

    def test_secondary_filters_wrap_at_narrow_width(self):
        self.assertTrue(cards._filter_wrap_required(960))
        self.assertTrue(cards._filter_wrap_required(1024))
        self.assertFalse(cards._filter_wrap_required(1200))

    def test_first_partial_loader_snapshot_stays_hidden_until_complete(self):
        self.assertFalse(cards._account_snapshot_ready(False, True))
        self.assertFalse(cards._account_snapshot_ready(True, True))
        self.assertTrue(cards._account_snapshot_ready(False, False))

    def test_csv_payload_drops_account_ids_titles_and_paths_but_keeps_numbers(self):
        row = {
            "ts": 123.5, "model": "gpt-test", "role": "主会话",
            "input": 100, "cached": 20, "output": 30, "reasoning": 10,
            "total": 140, "duration_ms": 900, "first_ms": 250,
            "account_key": "a" * 16, "thread_id": "private-thread",
            "title": "private title", "path": "C:/private/project",
        }
        safe = cards._raw_csv_usage_rows([row])[0]
        self.assertEqual(safe["total"], 140)
        self.assertEqual(safe["ts"], 123.5)
        self.assertNotIn("account_key", safe)
        self.assertNotIn("thread_id", safe)
        self.assertNotIn("title", safe)
        self.assertNotIn("path", safe)

    def test_export_is_locked_until_account_attribution_is_ready(self):
        key = "a" * 16
        self.assertFalse(cards._account_export_ready(False, True, {}, key))
        self.assertFalse(cards._account_export_ready(True, True, {}, key))
        self.assertFalse(cards._account_export_ready(True, False, None, key))
        self.assertFalse(cards._account_export_ready(True, False, {}, "invalid"))
        self.assertTrue(cards._account_export_ready(True, False, {}, key))
        self.assertTrue(cards._account_export_ready(True, False, {}, ""))
        self.assertTrue(cards._account_export_ready(True, False, {}, "*"))

    def test_exports_follow_selected_account_scope_without_crossing(self):
        account_a = "a" * 16
        account_b = "b" * 16
        rows = [
            {"account_key": account_a, "turn": "a1", "thread_id": "ta1",
             "title": "needle A", "model": "m1", "role": "主会话", "ts": 1700000000,
             "input": 12, "cached": 0, "output": 0, "reasoning": 0, "total": 12},
            {"account_key": account_a, "turn": "a2", "thread_id": "ta2",
             "title": "needle A2", "model": "m1", "role": "主会话", "ts": 1700000002,
             "input": 14, "cached": 0, "output": 0, "reasoning": 0, "total": 14},
            {"account_key": account_b, "turn": "b1", "thread_id": "tb1",
             "title": "needle B", "model": "m1", "role": "主会话", "ts": 1700000001,
             "input": 999, "cached": 0, "output": 0, "reasoning": 0, "total": 999},
            {"account_key": "", "turn": "u1", "thread_id": "tu1",
             "title": "needle unknown", "model": "m1", "role": "主会话", "ts": 1700000003,
             "input": 5, "cached": 0, "output": 0, "reasoning": 0, "total": 5},
        ]
        options = dict(since=1699999999, until=1700000100, model="m1", source="全部来源",
                       parents={}, active_day=None, merge_children=True, search="needle")
        for key, expected in ((account_a, ["a1", "a2"]), (account_b, ["b1"]),
                              ("", ["u1"]), ("*", ["a1", "a2", "b1", "u1"])):
            with self.subTest(account_scope=key or "unassigned"):
                selected = cards._selected_export_rows(rows, key, **options)
                self.assertEqual([row["turn"] for row in selected], expected)
                self.assertEqual([row["total"] for row in selected], [
                    next(row["total"] for row in rows if row["turn"] == turn)
                    for turn in expected
                ])

    def test_zero_total_shares_are_safe(self):
        ranked = cards._account_share_rows(
            [{"account_key": "a" * 16, "total": 0}], "a" * 16
        )
        self.assertEqual(ranked[0]["share"], 0)


    def test_account_labels_mask_hashes_and_disambiguate_suffix_collisions(self):
        first = "111111111111aaaa"
        second = "222222222222aaaa"
        choices = cards._account_choice_pairs([], {first, second}, "")
        labels = [label for label, key in choices if key not in ("", "*")]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertTrue(all("…" in label for label in labels))
        self.assertTrue(all(key not in label for label, key in choices if key))

    def test_current_scope_defaults_tracks_account_switch_and_machine_all(self):
        class Value:
            def __init__(self, value=""):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value
        class Combo:
            def configure(self, **kwargs):
                self.values = kwargs["values"]

        page = object.__new__(cards._CardsPage)
        account_a, account_b = "a" * 16, "b" * 16
        page.account_box = Combo()
        page.model_box = Combo()
        page.source_box = Combo()
        page.model_var = Value("全部模型")
        page.source_var = Value("全部来源")
        page.parents = {}
        page.account_var = Value()
        page.account_status_var = Value()
        page.current_account = account_a
        page._follows_current_account = True
        page.account_key = ""
        page.all_rows = [
            {"account_key": account_a, "turn": "a"},
            {"account_key": account_b, "turn": "b"},
            {"account_key": "", "turn": "unknown"},
        ]
        page.local_account_keys = {account_a, account_b}
        page.rows = []
        page._data_revision = 0
        page._session_cache_key = None
        page._chart_signature = None
        page._suspend_filters = False
        page._account_loading_seen = False
        page._machine_ranking_open = False
        page.render = Mock()
        page._update_account_choices()
        self.assertEqual(page.account_key, account_a)
        self.assertEqual([row["turn"] for row in page.rows], ["a"])
        page.current_account = account_b
        page._update_account_choices()
        self.assertEqual(page.account_key, account_b)
        self.assertEqual([row["turn"] for row in page.rows], ["b"])
        page.account_var.set("本机全部")
        page._account_changed()
        self.assertEqual(page.account_key, "*")
        self.assertEqual(len(page.rows), 3)
        self.assertFalse(page._follows_current_account)

    def test_account_switch_rebuilds_model_and_source_choices_and_resets_stale_values(self):
        class Value:
            def __init__(self, value=""):
                self.value = value
            def get(self):
                return self.value
            def set(self, value):
                self.value = value
        class Combo:
            def __init__(self, values):
                self.values = values
            def configure(self, **kwargs):
                self.values = kwargs["values"]

        page = object.__new__(cards._CardsPage)
        account_a, account_b = "a" * 16, "b" * 16
        page.account_choices = {"当前账号": account_a, "账号 B": account_b,
                               "未归属": "", "本机全部": "*"}
        page.account_var = Value("账号 B")
        page.account_key = account_a
        page.current_account = account_a
        page._follows_current_account = True
        page.all_rows = [
            {"account_key": account_a, "turn": "a", "model": "model-a",
             "thread_id": "child-a"},
            {"account_key": account_b, "turn": "b", "model": "model-b",
             "thread_id": None},
            {"account_key": "", "turn": "main", "model": "model-main",
             "thread_id": "main"},
        ]
        page.rows = [page.all_rows[0]]
        page.parents = {"child-a": "parent-a"}
        page.model_var = Value("model-a")
        page.source_var = Value("子代理")
        page.model_box = Combo(("全部模型", "model-a"))
        page.source_box = Combo(("全部来源", "子代理"))
        page._suspend_filters = False
        page._data_revision = 0
        page._session_cache_key = None
        page._chart_signature = None
        page.account_status_var = Value("")
        page._account_loading_seen = False
        page._machine_ranking_open = False
        page.render = Mock()

        page._account_changed()

        self.assertEqual(page.account_key, account_b)
        self.assertEqual([row["turn"] for row in page.rows], ["b"])
        self.assertEqual(page.model_box.values, ("全部模型", "model-b"))
        self.assertEqual(page.source_box.values, ("全部来源", "旧记录"))
        self.assertEqual(page.model_var.get(), "全部模型")
        self.assertEqual(page.source_var.get(), "全部来源")
        page.render.assert_called_once_with(reset=True)

        page.account_var.set("本机全部")
        page._account_changed()
        self.assertEqual(page.model_box.values, ("全部模型", "model-a", "model-b", "model-main"))
        self.assertEqual(page.source_box.values, ("全部来源", "主会话", "子代理", "旧记录"))
        self.assertEqual(page.model_var.get(), "全部模型")
        self.assertEqual(page.source_var.get(), "全部来源")
    def _export_page(self, rows, *, loading=False):
        class Value:
            def __init__(self, value): self.value = value
            def get(self): return self.value
            def set(self, value): self.value = value
        class Loader:
            def snapshot(self): return ({}, [], loading, 1)
        page = object.__new__(cards._CardsPage)
        page.account_loader = Loader()
        page._account_ready = True
        page.account_key = "a" * 16
        page.all_rows = rows
        page.parents = {}
        page.active_day = None
        page.page = None
        page.open_export = Mock()
        page.range_var = Value("全部")
        page.range_from_var = Value("")
        page.range_to_var = Value("")
        page.model_var = Value("全部模型")
        page.source_var = Value("全部来源")
        page.agent_var = Value("合并子代理")
        page.search_var = Value("")
        page.status_var = Value("")
        return page

    def test_selected_csv_callback_exports_only_sanitized_selected_account_rows(self):
        row = {"account_key": "a" * 16, "turn": "private-turn",
               "thread_id": "private-thread", "title": "private title",
               "path": "C:/private/path", "model": "gpt-test", "role": "主会话",
               "ts": 1700000000, "input": 5, "cached": 1, "output": 2,
               "reasoning": 1, "total": 8, "duration_ms": 100,
               "first_ms": 10}
        page = self._export_page([row])
        with patch.object(cards, "range_bounds", return_value=(0, None)), \
             patch.object(cards.filedialog, "asksaveasfilename", return_value="safe.csv"), \
             patch("ccc.usage_csv.export", return_value=1) as export_csv, \
             patch.object(cards.messagebox, "showinfo"):
            page._export_selected_csv()
        exported_rows = export_csv.call_args.args[1]
        self.assertEqual(len(exported_rows), 1)
        self.assertEqual(exported_rows[0]["total"], 8)
        for private in ("account_key", "thread_id", "title", "path", "turn"):
            self.assertNotIn(private, exported_rows[0])
        self.assertNotIn("a" * 16, repr(exported_rows))
        page.open_export.assert_not_called()

    def test_export_is_disabled_while_loading_and_empty_data_never_opens_dialog(self):
        page = self._export_page([], loading=True)
        with patch.object(cards.filedialog, "asksaveasfilename") as save_dialog:
            page._export_selected_csv()
        save_dialog.assert_not_called()
        self.assertIn("尚未就绪", page.status_var.get())
        page.account_loader = type("ReadyLoader", (), {
            "snapshot": lambda _self: ({}, [], False, 2)
        })()
        with patch.object(cards, "range_bounds", return_value=(0, None)), \
             patch.object(cards.filedialog, "asksaveasfilename") as save_dialog, \
             patch.object(cards.messagebox, "showinfo") as info:
            page._export_selected_csv()
        save_dialog.assert_not_called()
        info.assert_called_once()

    def test_account_filter_controls_share_one_row_when_wide(self):
        root = tk.Tk()
        root.geometry("1460x430")
        try:
            content = tk.Frame(root, bg=cards.BG)
            content.pack(fill="both", expand=True)
            page = object.__new__(cards._CardsPage)
            page.content = content
            page.page = root
            page._toggle_machine_ranking = lambda: None
            page._export_selected_csv = lambda: None
            page._build_account_filter()
            root.update_idletasks()
            root.update()
            self.assertEqual(page.account_selector_row.winfo_y(),
                             page.account_actions_row.winfo_y())
            self.assertIs(page.account_status_label.master, page.account_actions_row)
            self.assertGreater(page.account_box.winfo_width(), 300)
        finally:
            root.destroy()

    def test_legacy_export_summary_uses_plain_language_and_hides_unavailable_action(self):
        def build_summary(open_export):
            root = tk.Tk()
            content = tk.Frame(root, bg=cards.BG)
            content.pack(fill="both", expand=True)
            page = object.__new__(cards._CardsPage)
            page.content = content
            page.open_export = open_export
            page._build_summary()
            root.update_idletasks()
            texts = []
            pending = [content]
            while pending:
                widget = pending.pop()
                pending.extend(widget.winfo_children())
                try:
                    value = widget.cget("text")
                except tk.TclError:
                    continue
                if value:
                    texts.append(str(value))
            root.destroy()
            return texts

        unavailable = build_summary(None)
        self.assertIn("使用上方导出", unavailable)
        self.assertNotIn("旧导出未配置", unavailable)
        self.assertNotIn("旧入口范围", unavailable)
        available = build_summary(Mock())
        self.assertIn("更多统计与导出 ↗", available)
        self.assertNotIn("包含全部账号数据", available)  # explanation is behind the help button
    def test_account_filter_controls_fit_as_separate_rows_at_390px(self):
        root = tk.Tk()
        root.geometry("390x430")
        try:
            content = tk.Frame(root, bg=cards.BG)
            content.pack(fill="both", expand=True)
            page = object.__new__(cards._CardsPage)
            page.content = content
            page.page = root
            page._toggle_machine_ranking = lambda: None
            page._export_selected_csv = lambda: None
            page._build_account_filter()
            root.update_idletasks()
            root.update()
            self.assertGreater(page.account_box.winfo_width(), 100)
            self.assertGreater(page.account_actions_row.winfo_y(),
                               page.account_selector_row.winfo_y())
            self.assertEqual(page.account_status_var.get(), "")
            page.account_status_var.set("归属读取中，暂用已缓存结果")
            root.update()
            self.assertGreater(page.account_status_label.winfo_width(), 100)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()





