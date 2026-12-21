import unittest
import tkinter as tk
import time
import copy
from types import SimpleNamespace
from unittest.mock import Mock

from ccc.cards_ui import (
    INITIAL_CARD_COUNT, PAGE_SIZE, _CardsPage, _compact_count, _machine_rankings, group_sessions,
)


def row(turn, thread_id, total, *, model="gpt-test", ts=100):
    return {
        "turn": turn,
        "thread_id": thread_id,
        "title": "会话 " + (thread_id or "旧记录"),
        "role": "普通对话",
        "model": model,
        "ts": ts,
        "input": total - 10,
        "cached": 5,
        "output": 10,
        "reasoning": 2,
        "total": total,
        "duration_ms": 1000,
        "first_ms": 200,
    }


class ChartNumberFormattingTests(unittest.TestCase):
    def test_chart_tick_format_is_unchanged(self):
        self.assertEqual(_compact_count(1234), "1,234")
        self.assertEqual(_compact_count(1_340_000), "134万")
        self.assertEqual(_compact_count(1_199_000_000), "11.99亿")


class SessionCardGroupingTests(unittest.TestCase):
    def test_independent_mode_keeps_parent_and_child_separate(self):
        rows = [row("p1", "parent", 100), row("c1", "child", 40)]
        groups = group_sessions(rows, {"child": "parent"}, merge_children=False)

        self.assertEqual(len(groups), 2)
        by_id = {group["thread_id"]: group for group in groups}
        self.assertEqual(by_id["parent"]["total"], 100)
        self.assertEqual(by_id["child"]["total"], 40)
        self.assertEqual(by_id["child"]["parent_thread_id"], "parent")

    def test_merge_mode_counts_parent_child_and_grandchild_once(self):
        rows = [
            row("p1", "parent", 100),
            row("c1", "child", 40),
            row("g1", "grandchild", 20),
            row("c2", "child", 30),
        ]
        parents = {"child": "parent", "grandchild": "child"}
        groups = group_sessions(rows, parents, merge_children=True)

        self.assertEqual(len(groups), 1)
        group = groups[0]
        self.assertEqual(group["thread_id"], "parent")
        self.assertEqual(group["rounds"], 4)
        self.assertEqual(group["total"], 190)
        self.assertEqual(group["input"], 150)
        self.assertEqual(group["cached"], 20)
        self.assertEqual(set(group["child_thread_ids"]), {"child", "grandchild"})
        self.assertEqual({item["turn"] for item in group["rows"]}, {"p1", "c1", "g1", "c2"})

    def test_child_without_parent_mapping_stays_independent(self):
        rows = [row("p1", "parent", 100), row("orphan", "orphan", 25)]
        groups = group_sessions(rows, {"some-other-child": "parent"}, merge_children=True)

        self.assertEqual(len(groups), 2)
        self.assertEqual({group["total"] for group in groups}, {25, 100})

    def test_missing_thread_ids_are_not_accidentally_combined(self):
        rows = [row("legacy-1", None, 10), row("legacy-2", None, 20)]
        groups = group_sessions(rows)

        self.assertEqual(len(groups), 2)
        self.assertEqual(sum(group["total"] for group in groups), 30)

    def test_duplicate_turn_is_counted_once(self):
        item = row("same-turn", "parent", 50)
        groups = group_sessions([item, dict(item)])

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["rounds"], 1)
        self.assertEqual(groups[0]["total"], 50)

    def test_parent_cycle_is_handled_deterministically(self):
        rows = [row("a1", "a", 10), row("b1", "b", 20)]
        groups = group_sessions(rows, {"a": "b", "b": "a"}, merge_children=True)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["thread_id"], "a")
        self.assertEqual(groups[0]["total"], 30)


class MachineRankingTests(unittest.TestCase):
    def test_keeps_real_titles_starting_with_role_and_fixes_generated_placeholders(self):
        real = dict(row("real", "thread-ff3b665a", 10), title="普通对话也能有正式标题")
        placeholder = dict(row("old", "thread-ddc02b17", 20), title="普通对话 ddc02b17")
        unnamed = dict(row("unnamed", "thread-ff112299", 30), title="")
        duplicate_title = dict(real, turn="duplicate-title", thread_id="thread-ffaacde1")
        sessions = {item["thread_id"]: item for item in group_sessions(
            [real, placeholder, unnamed, duplicate_title]
        )}
        self.assertEqual(sessions["thread-ff3b665a"]["title"], real["title"])
        self.assertEqual(sessions["thread-ddc02b17"]["title"], "普通对话 · …ddc02b17")
        self.assertEqual(sessions["thread-ff112299"]["title"], "普通对话 · …ff112299")
        self.assertEqual(sessions["thread-ffaacde1"]["title"], real["title"])
        self.assertNotEqual(sessions["thread-ff3b665a"]["short_id"], sessions["thread-ffaacde1"]["short_id"])

    def test_child_title_not_presented_as_missing_parent_title(self):
        child = row("child-turn", "child-11112222", 12)
        [session] = group_sessions([child], {child["thread_id"]: "parent-aa331234"})
        self.assertEqual(session["title"], "父会话 · …aa331234")

    def test_unknown_is_not_current_or_ranked_exact_counts_and_machine_share(self):
        huge = 9_007_199_254_740_993
        win = dict(row("old", "id-win", huge, ts=1), account_key="1" * 16)
        other = dict(row("new", "id-contender", 1000, ts=2000000000), account_key="2" * 16)
        unknown = dict(row("unassigned", "id-unassigned", huge + 1), account_key="")
        sessions, accounts, unattributed, rank, total = _machine_rankings(
            [win, other, unknown, dict(unknown)], {}, ""
        )
        self.assertEqual([group["thread_id"] for group in sessions],
                         ["id-unassigned", "id-win", "id-contender"])
        self.assertEqual(total, huge * 2 + 1001)
        self.assertIsNone(rank)
        self.assertEqual(accounts[0]["total"], huge)
        self.assertEqual(unattributed["total"], huge + 1)
        self.assertAlmostEqual(sum(item["share"] for item in [*accounts, unattributed]), 1)
        self.assertEqual(_machine_rankings([win, other, unknown], {}, "2" * 16)[3], 2)

    def test_merged_conflicting_attribution_is_not_assigned_to_parent_owner(self):
        current = "111111111111aaaa"
        other = "222222222222aaaa"
        rows = [dict(row(f"round-{i}", f"id-{i}", 25), account_key=key)
                for i, key in enumerate((current, other, ""))]
        result = _machine_rankings(rows, {"id-1": "id-0", "id-2": "id-0"}, current)
        sessions, accounts, unattributed, current_rank, _ = result
        self.assertEqual(sessions[0]["account_label"], "2 个账号 + 未归属")
        self.assertEqual(len({account["account_label"] for account in accounts}), 2)
        self.assertTrue(all(current not in account["account_label"] for account in accounts))
        self.assertEqual(unattributed["total"], 25)
        self.assertEqual(current_rank, 1)


class FilterWheelTests(unittest.TestCase):
    def setUp(self):
        self.page = object.__new__(_CardsPage)
        self.page._wheel_remainder = 0
        self.page.form_view = Mock()
        self.page._schedule_daily_hover_refresh = Mock()
        self.combo = Mock()
        self.combo.instate.return_value = False

    def test_filter_bindings_are_widget_local_and_stop_class_value_switch(self):
        self.page._bind_filter_wheel(self.combo)
        self.assertEqual([call.args[0] for call in self.combo.bind.call_args_list],
                         ["<MouseWheel>", "<Button-4>", "<Button-5>"])
        for delta in (-40, -40, -40):
            self.assertEqual(self.page._filter_mousewheel(
                SimpleNamespace(widget=self.combo, delta=delta, num="??")
            ), "break")
        self.assertEqual([c.args[0].delta for c in self.page.form_view.scroll_wheel.call_args_list], [-40] * 3)
        self.assertEqual(self.page._schedule_daily_hover_refresh.call_count, 3)

    def test_linux_events_and_open_menu_behavior(self):
        event = SimpleNamespace(widget=self.combo, num=4, delta=0)
        self.assertEqual(self.page._filter_mousewheel(event), "break")
        self.page.form_view.scroll_wheel.assert_called_once_with(event)
        self.combo.instate.return_value = True
        self.assertIsNone(self.page._filter_mousewheel(event))
        self.page.form_view.scroll_wheel.assert_called_once_with(event)


class CardsPageBatchRenderingTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk is unavailable: {exc}")
        self.root.withdraw()
        self.page = _CardsPage(self.root, object())

    def tearDown(self):
        if hasattr(self, "root"):
            try:
                self.root.destroy()
            except tk.TclError:
                pass

    def test_enriching_only_status_refreshes_existing_chart_and_turn_labels(self):
        page = self.page
        measured = row("turn-one", "native", 250, ts=int(time.time()))
        page.store = Mock()
        page.store.usage_rows.return_value = [measured]
        page.store.parents.return_value = {}
        page.store.history.return_value = []
        page.store.get.return_value = None
        page.account_loader = Mock()
        page.account_loader.snapshot.return_value = ({}, [], False, 1)
        def refresh_and_wait():
            page.refresh()
            deadline=time.monotonic()+4
            while page._snapshot_running and time.monotonic()<deadline:
                self.root.update()
                time.sleep(.005)
            self.assertEqual(page.load_state, "ready")
        refresh_and_wait()
        before = page.usage_signature
        page.store.usage_rows.return_value = [dict(measured, usage_status="failed")]
        refresh_and_wait()
        self.assertNotEqual(page.usage_signature, before)
        self.assertEqual(sum(day.get("interrupted_tokens", 0) for day in page.daily_series), 250)
        session, = page.sessions
        self.assertEqual(session["total"], 250)
        scene=page.session_scene
        scene.set_data([session],expanded={session["key"]},price_for=page._price_for_conversation)
        scene.paint(0,1024,scene.measure(1024))
        rendered=[page.scroll.itemcget(i,"text") for i in page.scroll.find_withtag(scene.tag)
                  if page.scroll.type(i)=="text"]
        self.assertTrue(any("失败" in text for text in rendered))

    def test_native_widget_for_each_closed_filter_scrolls_outer_not_filter(self):
        self.root.deiconify()
        self.root.geometry("1060x460")
        self.root.update()
        page = self.page
        class_wheel = Mock()
        page.page.bind_class("TCombobox", "<MouseWheel>", class_wheel, add="+")
        combos = [page.account_box, page.model_box, page.source_box]
        combos.extend(widget for widget in page.filter_aux.winfo_children()
                      if isinstance(widget, tk.ttk.Combobox))
        self.assertEqual(len(combos), 5)
        for combo in combos:
            with self.subTest(combo=str(combo)):
                combo.configure(values=("first", "second"))
                page._suspend_filters = True
                combo.current(0)
                page._suspend_filters = False
                page.scroll.yview_moveto(0)
                self.assertTrue(combo.winfo_ismapped())
                combo.event_generate("<MouseWheel>", delta=-120)
                self.root.update()
                self.assertEqual(combo.get(), "first")
                self.assertGreater(page.scroll.yview()[0], 0)
        class_wheel.assert_not_called()

    def test_usage_defaults_to_machine_all_through_account_refresh(self):
        import tkinter as tk
        from ccc.cards_ui import _CardsPage
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"No graphics display: {exc}")
        self.addCleanup(root.destroy)
        page = _CardsPage(root, None)
        account_a, account_b = "a"*16, "b"*16
        rows = [dict(row("first","id-a",40),account_key=account_a),
                dict(row("second","id-b",50),account_key=account_b),
                dict(row("third","id-c",60),account_key="")]
        page.all_rows = rows
        page.local_account_keys = {account_a,account_b}
        self.assertEqual(page.account_key, "*")
        for account in (account_a, account_b, ""):
            page.current_account = account
            page._update_account_choices()
            self.assertEqual(page.account_var.get(), "本机全部")
            self.assertEqual(page.rows, rows)
        page.account_key = "removed"
        page.current_account = account_a
        page._update_account_choices()
        self.assertEqual(page.account_key, "*")

    def test_ranking_uses_all_rows_even_if_active_filters_exclude_top_row(self):
        self.root.deiconify()
        self.root.geometry("1060x700")
        page = self.page
        top = dict(row("older", "older-aa224466", 80000, ts=1),
                   title="普通对话空投复盘", account_key="")
        small = dict(row("today", "fresh-bb664422", 1, ts=time.time()),
                     title="当前筛选后的会话", account_key="2" * 16)
        page.all_rows = [top, small]
        page.rows = [small]
        page.current_account = "2" * 16
        page.range_var.set("今日")
        page._toggle_machine_ranking()
        self.root.update()
        texts = []
        def walk(widget):
            if isinstance(widget, tk.Label):
                texts.append(str(widget.cget("text")))
            if isinstance(widget, tk.ttk.Treeview):
                for item in widget.get_children():
                    texts.extend(str(v) for v in widget.item(item,"values"))
            for child in widget.winfo_children():
                walk(child)
        walk(page.machine_ranking)
        self.assertIn("本机 Token 总榜 · 全部历史", texts)
        self.assertIn("普通对话空投复盘", texts)
        self.assertIn("8万", texts)
        self.assertIn("未归属", texts)
        self.assertEqual(sum("当前账号" in label for label in texts), 2)

    def _recent_rows(self, count, prefix="session"):
        now = int(time.time())
        return [
            row(f"{prefix}-turn-{index}", f"{prefix}-{index}", 100 + index,
                model="gpt-a" if index % 2 == 0 else "gpt-b",
                ts=now - index * 60)
            for index in range(count)
        ]

    def _pump_events(self, duration=0.15):
        deadline = time.perf_counter() + duration
        while time.perf_counter() < deadline:
            self.root.update()
            time.sleep(0.002)
        self.root.update_idletasks()

    def _visible_card_titles(self):
        self.root.update_idletasks()
        return [s["title"] for s in self.page.session_scene.sessions]

    def _summary_snapshot(self):
        return {
            "labels": {
                key: widget.cget("text")
                for key, widget in self.page.summary_values.items()
            },
            "composition": copy.deepcopy(self.page.composition_usage),
            "daily_series": copy.deepcopy(self.page.daily_series),
            "model_data": copy.deepcopy(self.page.model_data),
        }

    def test_initial_render_shows_two_cards_without_automatic_loading(self):
        self.page.rows = self._recent_rows(10)
        self.page.render(reset=True)

        expected_titles = [session["title"] for session in self.page.sessions]
        self.assertEqual(INITIAL_CARD_COUNT, 2)
        self.assertEqual(self._visible_card_titles(), expected_titles[:2])
        self.assertGreater(self.page.session_scene.remaining,0)
        self.assertEqual(self.page.session_scene.remaining,8)
        self.assertIn("2 个已显示", self.page.list_meta_var.get())

        self._pump_events()

        self.assertEqual(self._visible_card_titles(), expected_titles[:2])
        self.assertIn("2 个已显示", self.page.list_meta_var.get())

    def test_load_more_appends_in_order_without_duplicates_and_preserves_summary(self):
        self.page.rows = self._recent_rows(PAGE_SIZE * 2 + 5)
        self.page.render(reset=True)
        expected_titles = [session["title"] for session in self.page.sessions]
        summary_before = self._summary_snapshot()
        self.assertEqual(self._visible_card_titles(), expected_titles[:INITIAL_CARD_COUNT])
        self.assertGreater(self.page.session_scene.remaining,0)

        for expected_count in (INITIAL_CARD_COUNT + PAGE_SIZE,
                               INITIAL_CARD_COUNT + PAGE_SIZE * 2,
                               len(expected_titles)):
            self.page._load_more()
            self.root.update_idletasks()
            visible_titles = self._visible_card_titles()
            self.assertEqual(visible_titles, expected_titles[:expected_count])
            self.assertEqual(len(visible_titles), len(set(visible_titles)))
            self.assertEqual(self._summary_snapshot(), summary_before)
            self.assertIn(f"{expected_count} 个已显示", self.page.list_meta_var.get())

        self.assertEqual(self.page.session_scene.remaining,0)

    def test_sort_agent_mode_and_filters_restart_from_first_page(self):
        now = int(time.time())
        rows = self._recent_rows(16)
        rows.extend((
            row("parent-turn", "parent", 800, model="gpt-a", ts=now),
            row("child-turn", "child", 700, model="gpt-b", ts=now - 10),
            row("legacy-turn", None, 600, model="gpt-b", ts=now - 20),
        ))
        self.page.rows = rows
        self.page.parents = {"child": "parent"}
        self.page.render(reset=True)

        merged = next(session for session in self.page.sessions
                      if session["thread_id"] == "parent")
        self.assertEqual(merged["rounds"], 2)

        self.page._load_more()
        self.page.agent_var.set("独立显示")
        self.root.update_idletasks()
        self.assertEqual(self.page.limit, INITIAL_CARD_COUNT)
        self.assertEqual(len(self.page.sessions), 19)
        self.assertEqual(
            self._visible_card_titles(),
            [session["title"] for session in self.page.sessions[:INITIAL_CARD_COUNT]],
        )

        self.page.sort_var.set("最近活跃")
        self.root.update_idletasks()
        timestamps = [session["latest_ts"] for session in self.page.sessions]
        self.assertEqual(timestamps, sorted(timestamps, reverse=True))
        self.assertEqual(self.page.limit, INITIAL_CARD_COUNT)

        self.page.model_var.set("gpt-b")
        self.page.source_var.set("子代理")
        self.root.update_idletasks()
        self.assertEqual(len(self.page.sessions), 1)
        self.assertEqual(self.page.sessions[0]["thread_id"], "child")
        self.assertEqual(self._visible_card_titles(), [self.page.sessions[0]["title"]])

        self.page.agent_var.set("合并子代理")
        self.root.update_idletasks()
        self.assertEqual(len(self.page.sessions), 1)
        self.assertEqual(self.page.sessions[0]["thread_id"], "parent")
        self.assertIn("child", self.page.sessions[0]["thread_ids"])

        self.page.source_var.set("旧记录")
        self.root.update_idletasks()
        self.assertEqual(len(self.page.sessions), 1)
        self.assertIsNone(self.page.sessions[0]["thread_id"])
        self.assertEqual(self._visible_card_titles(), [self.page.sessions[0]["title"]])


if __name__ == "__main__":
    unittest.main()
