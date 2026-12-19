import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from ccc.opening_usage_ui import (
    PERIODS, _draw_chart, _group_rows, _metrics, _opening_column, _period_segment_index,
    _period_start, _read_rows,
)


class FakeStore:
    def __init__(self, rows):
        self.rows = rows
        self.since = None
        self.openings_calls = 0

    def openings(self, since=0):
        self.openings_calls += 1
        self.since = since
        return list(self.rows)

    def usage_rows(self, _since=0):
        raise AssertionError("opening usage must never read ordinary session usage")


class FakeFont:
    def __init__(self, **_kwargs): pass
    def metrics(self, _key): return 13
    def measure(self, label): return sum(12 if ord(c)>127 else 6 for c in label)


class FakeCanvas:
    def __init__(self, width, height=150):
        self.width,self.height=width,height
        self.text_x,self.line_x=[],[]
        self.items,self.bindings={},{}
        self.next_id=0
        self.removed_bindings=[]
    def delete(self, tag):
        self.items={key:item for key,item in self.items.items() if tag not in ("all",item[2].get("tags"))}
    def winfo_width(self): return self.width
    def winfo_reqwidth(self): return 450
    def winfo_height(self): return self.height
    def winfo_reqheight(self): return 150
    def _item(self,kind,coords,options):
        self.next_id+=1
        self.items[self.next_id]=(kind,coords,options)
        return self.next_id
    def create_text(self,x,y,**options):
        self.text_x.append(x)
        return self._item("text",(x,y),options)
    def create_line(self,*coords,**options):
        self.line_x.extend(coords[0::2])
        return self._item("line",coords,options)
    def create_rectangle(self,*coords,**options):
        self.line_x.extend(coords[0::2])
        return self._item("rectangle",coords,options)
    def bind(self,sequence,handler):
        self.next_id+=1
        self.bindings[sequence]=(self.next_id,handler)
        return self.next_id
    def unbind(self,sequence,funcid):
        assert self.bindings.pop(sequence)[0]==funcid
        self.removed_bindings.append(funcid)
    def event(self,sequence,x=0,y=0):
        self.bindings[sequence][1](SimpleNamespace(x=x,y=y))
    def tagged(self,tag):
        return [item for item in self.items.values() if item[2].get("tags")==tag]


class OpeningUsageTests(unittest.TestCase):
    def test_period_start_uses_calendar_month_and_relative_ranges(self):
        now = datetime(2026, 12, 15, 12, 0).timestamp()
        month_start = datetime(2026, 12, 1).timestamp()
        self.assertEqual(_period_start("本月", now), int(month_start))
        self.assertEqual(_period_start("7天", now), int(now - 7 * 86400))
        self.assertEqual(_period_start("30天", now), int(now - 30 * 86400))
        self.assertEqual(_period_start("90天", now), int(now - 90 * 86400))
        self.assertEqual(_period_start("1年", now), int(now - 365 * 86400))
        self.assertEqual(_period_start("全部", now), 0)

    @patch("ccc.opening_usage_ui.tkfont.Font", FakeFont)
    def test_each_visible_period_has_a_date_and_compact_amount_without_hover(self):
        first = datetime(2026, 12, 1, 12)
        rows = [{"ts": (first + timedelta(days=i)).timestamp(),
                 "state": "confirmed", "total": 100000000 + i} for i in range(16)]
        narrow = FakeCanvas(250, 68)
        wide = FakeCanvas(1800, 150)
        for canvas in (narrow, wide):
            start, end, total, _ = _draw_chart(canvas, rows)
            self.assertEqual(total, 16)
            self.assertEqual(end, 16)
            self.assertLessEqual(max(canvas.line_x + canvas.text_x), canvas.width)
            dates = canvas.tagged("opening_date")
            amounts = canvas.tagged("opening_amount")
            self.assertEqual(dates[-1][2]["text"], "2026-12-16")
            self.assertEqual(amounts[-1][2]["text"], "1亿")
            self.assertEqual(len(dates), end - start)
            self.assertEqual(len(amounts), len(dates))
            for tags in (dates, amounts):
                extents = []
                for _, (x, y), options in tags:
                    half = FakeFont().measure(options["text"]) / 2
                    extents.append((x - half, x + half))
                    self.assertGreaterEqual(x - half, 0)
                    self.assertLessEqual(x + half, canvas.width)
                    self.assertLessEqual(y + 13, canvas.height)
                self.assertTrue(all(r0 < l1 for (_, r0), (l1, _) in zip(extents, extents[1:])))
        self.assertLess(len(narrow.tagged("opening_date")), len(rows))
        self.assertEqual(len(wide.tagged("opening_date")), len(rows))

    @patch("ccc.opening_usage_ui.tkfont.Font", FakeFont)
    def test_chart_retains_only_nonoccluding_hover_and_rebinds_across_redraw(self):
        rows = [{"ts": datetime(2026, 12, day, 12).timestamp(), "state": "confirmed", "total": total}
                for day, total in zip((15, 16, 17, 18, 18), (123456789, None, 0, 250, None))]
        canvas = FakeCanvas(480)
        _draw_chart(canvas, rows)
        before = [funcid for funcid, _ in canvas.bindings.values()]
        dates = canvas.tagged("opening_date")
        self.assertEqual([o["text"] for _, _, o in canvas.tagged("opening_amount")],
                         ["1.23亿", "—", "0", "250"])
        coverage = canvas.tagged("opening_coverage")
        self.assertEqual([o["text"] for _, _, o in coverage], ["缺 1 条", "缺 1 条"])
        self.assertEqual([co[0] for _, co, _ in coverage], [dates[1][1][0], dates[3][1][0]])
        for index, date in enumerate(dates):
            canvas.event("<Motion>", *date[1])
            hover = canvas.tagged("opening_hover")
            self.assertEqual(len(hover), 0 if index == 1 else 1)
            self.assertTrue(all(kind == "rectangle" and opt.get("outline") and not opt.get("fill")
                                for kind, _, opt in hover))
        canvas.event("<Leave>")
        self.assertFalse(canvas.tagged("opening_hover"))
        self.assertEqual(len(canvas.tagged("opening_missing")), 1)
        self.assertEqual(len(canvas.tagged("opening_zero")), 1)
        _draw_chart(canvas, rows, "month")
        self.assertEqual(canvas.removed_bindings, before)
        self.assertEqual([item[2]["text"] for item in canvas.tagged("opening_date")], ["2026-12"])
        self.assertEqual([item[2]["text"] for item in canvas.tagged("opening_amount")], ["1.23亿"])
        self.assertEqual([item[2]["text"] for item in canvas.tagged("opening_coverage")], ["缺 2 条"])
        _draw_chart(canvas, [])
        self.assertFalse(canvas.bindings)
        self.assertFalse(canvas.tagged("opening_hover"))

    @patch("ccc.opening_usage_ui.tkfont.Font", FakeFont)
    def test_long_series_can_page_through_every_group_and_keeps_scale(self):
        first = datetime(2026, 1, 1, 12)
        count = 133  # The previous renderer silently clipped every group beyond 120.
        rows = [{"ts": (first + timedelta(days=i)).timestamp(), "state": "confirmed",
                 "total": 2000 if i == 0 else 1000} for i in range(count)]
        older = 0
        seen = []
        while True:
            canvas = FakeCanvas(250)
            start, end, total, capacity = _draw_chart(canvas, rows, older=older)
            self.assertEqual(total, count)
            self.assertTrue(any(opt.get("text") == "2,000" for _, _, opt in canvas.items.values()))
            seen.extend([opt["text"] for _, _, opt in canvas.tagged("opening_date")])
            if start == 0:
                break
            self.assertEqual(end - start, capacity)
            older += capacity
        self.assertCountEqual(seen, [(first + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(count)])

    def test_groups_preserve_missing_only_days_and_do_not_round_exact_integer(self):
        now=datetime(2026,12,16,12).timestamp()
        exact=9007199254740993
        rows,_=_read_rows(FakeStore([
          {"ts":now,"state":"unknown","total":None},
          {"ts":now-86400,"state":"failed","total":exact},
        ]),now=now)
        dated,empty=_group_rows(rows)
        self.assertEqual(dated["values"]["failed"],exact)
        self.assertEqual(_opening_column(dated)[1], "9007.2万亿")
        self.assertIsNone(empty["total"])
        self.assertEqual(empty["missing"],1)

    @patch("ccc.opening_usage_ui.messagebox.showinfo")
    @patch("ccc.opening_usage_ui.tkfont.Font", FakeFont)
    def test_double_click_shows_exact_opening_amount(self, showinfo):
        rows = [{"ts": datetime(2026, 12, 16, 12).timestamp(),
                 "state": "confirmed", "total": 1_234_567_891_234}]
        canvas = FakeCanvas(480)
        _draw_chart(canvas, rows)
        amount = canvas.tagged("opening_amount")[0]
        self.assertEqual(amount[2]["text"], "1.23万亿")
        canvas.event("<Double-Button-1>", *amount[1])
        showinfo.assert_called_once_with(
            "精确 Token 数量", "2026-12-16  1,234,567,891,234", parent=canvas,
        )

    def test_period_hit_targets_use_actual_wide_and_narrow_canvas_widths(self):
        for width in (320, 900):
            for index in range(len(PERIODS)):
                x = 3 + (width - 6) * (index + 0.5) / len(PERIODS)
                self.assertEqual(_period_segment_index(x, width), index)
        self.assertEqual(_period_segment_index(319, 320), len(PERIODS) - 1)

    def test_nine_openings_keep_seven_missing_values_out_of_totals(self):
        rows = [
            {"state": "unknown", "total": None} for _ in range(7)
        ] + [
            {"state": "confirmed", "total": 1200},
            {"state": "failed", "total": 800},
        ]
        self.assertEqual(_metrics(rows), {
            "success": 1, "total": 2000, "average": 1000,
            "missing": 7, "known_count": 2,
        })

    def test_monthly_grouping_spans_multiple_quota_resets(self):
        rows = [
            {"ts": datetime(year, month, 1, 12).timestamp(),
             "state": "confirmed", "total": 10}
            for year, month in ((2025, 12), (2026, 1), (2026, 12))
        ]
        monthly = _group_rows(rows, "month")
        self.assertEqual([row["key"] for row in monthly], [
            "2025-12", "2026-01", "2026-12",
        ])
        self.assertEqual([row["total"] for row in monthly], [10, 10, 10])

    def test_reads_only_openings_and_preserves_missing_token_values(self):
        now = 1_800_000_000
        store = FakeStore([
            {"ts": now - 10, "reset": now + 17_990, "model": "gpt-6", "total": 1200, "state": "confirmed"},
            {"ts": now - 20, "reset": None, "model": "gpt-6-mini", "total": None, "state": "pending"},
            {"ts": now - 30, "reset": now + 17_970, "model": None, "total": 0, "state": "failed"},
            {"ts": now + 5, "reset": None, "model": "future", "total": 99, "state": "confirmed"},
            {"ts": "invalid", "reset": None, "model": "bad", "total": 1, "state": "confirmed"},
        ])

        rows, since = _read_rows(store, "7天", now)

        self.assertEqual(store.openings_calls, 1)
        self.assertEqual(store.since, since)
        self.assertEqual([row["total"] for row in rows], [1200, None, 0])
        self.assertEqual(rows[1]["model"], "gpt-6-mini")
        self.assertEqual(rows[2]["model"], "—")
        self.assertEqual(rows[0]["state"], "confirmed")

    def test_metrics_do_not_turn_missing_values_into_zero(self):
        rows = [
            {"state": "confirmed", "total": 1200},
            {"state": "confirmed", "total": None},
            {"state": "pending", "total": 600},
            {"state": "failed", "total": None},
        ]

        self.assertEqual(_metrics(rows), {
            "success": 2,
            "total": 1800,
            "average": 900,
            "missing": 2,
            "known_count": 2,
        })
        self.assertEqual(_metrics([{"state": "confirmed", "total": None}])["average"], None)

    def test_tk_historical_day_and_detail_selection_survive_insert_then_jump_to_latest(self):
        import tkinter as tk
        from tkinter import ttk
        from ccc.opening_usage_ui import build
        from tests.test_appointment_ui import walk
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: "+str(exc))
        self.addCleanup(root.destroy)
        root.geometry("660x730+90+90")
        first=datetime(2026,10,1,12)
        def receipt(day):
            return {"ts":(first+timedelta(days=day)).timestamp(),"state":"confirmed","total":10000+day}
        store=FakeStore([receipt(day) for day in range(36)])
        with patch("ccc.opening_usage_ui.time",return_value=(first+timedelta(days=36,hours=3)).timestamp()):
            refresh=build(root,store)
            root.update()
            chart=next(w for w in walk(root) if isinstance(w,tk.Canvas) and w.find_withtag("opening_date"))
            visible=lambda:[chart.itemcget(i,"text") for i in chart.find_withtag("opening_date")]
            self.assertEqual(visible()[-1],(first+timedelta(days=35)).strftime("%Y-%m-%d"))
            button=lambda text:next(w for w in walk(root) if isinstance(w,tk.Button) and w.cget("text")==text)
            button("‹ 较早").invoke()
            root.update()
            historical=visible()
            self.assertNotIn((first+timedelta(days=35)).strftime("%Y-%m-%d"),historical)
            tree=next(w for w in walk(root) if isinstance(w,ttk.Treeview))
            selected=tree.get_children()[13]
            tree.see(selected)
            tree.selection_set(selected)
            store.rows.append(receipt(36))
            refresh()
            root.update()
            self.assertEqual(visible(),historical)
            self.assertEqual(tree.selection(),(selected,))
            button("回到最新").invoke()
            root.update()
            self.assertEqual(visible()[-1],(first+timedelta(days=36)).strftime("%Y-%m-%d"))
            button("‹ 较早").invoke()
            root.update()
            self.assertNotEqual(visible()[-1],(first+timedelta(days=36)).strftime("%Y-%m-%d"))
            period_bar=next(w for w in walk(root) if isinstance(w,tk.Canvas) and w is not chart)
            x=int(3+(period_bar.winfo_width()-6)*(2+.5)/len(PERIODS)) # 30 days
            period_bar.event_generate("<Button-1>",x=x,y=16)
            root.update()
            self.assertEqual(visible()[-1],(first+timedelta(days=36)).strftime("%Y-%m-%d"))
            self.assertEqual(tree.selection(),())
            self.assertEqual(tree.yview()[0],0)

    def test_daily_and_monthly_groups_sum_known_tokens_by_state(self):
        first = datetime(2026, 12, 2, 9, 0).timestamp()
        second = datetime(2026, 12, 2, 18, 0).timestamp()
        third = datetime(2026, 12, 3, 9, 0).timestamp()
        rows = [
            {"ts": first, "state": "confirmed", "total": 100},
            {"ts": second, "state": "pending", "total": 50},
            {"ts": third, "state": "failed", "total": 25},
            {"ts": third, "state": "confirmed", "total": None},
        ]

        daily = _group_rows(rows, "day")
        monthly = _group_rows(rows, "month")

        self.assertEqual([item["key"] for item in daily], ["2026-12-02", "2026-12-03"])
        self.assertEqual(daily[0]["total"], 150)
        self.assertEqual(daily[1]["total"], 25)
        self.assertEqual(len(monthly), 1)
        self.assertEqual(monthly[0]["total"], 175)
        self.assertEqual(monthly[0]["values"]["confirmed"], 100)
        self.assertEqual(monthly[0]["values"]["pending"], 50)
        self.assertEqual(monthly[0]["values"]["failed"], 25)


if __name__ == "__main__":
    unittest.main()
