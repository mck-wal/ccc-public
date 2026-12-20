import unittest
from datetime import datetime, timedelta

from ccc.usage_charts import (
    daily_usage,
    daily_model_usage,
    date_range_bounds,
    filter_rows,
    model_usage,
    range_bounds,
    range_start,
    remaining_percent,
    source_of,
    totals,
)


def row(turn, thread, ts, model, input_tokens, cached, output, total=None):
    return {
        "turn": turn,
        "thread_id": thread,
        "ts": ts,
        "model": model,
        "input": input_tokens,
        "cached": cached,
        "output": output,
        "reasoning": 0,
        "total": input_tokens + output if total is None else total,
    }


class UsageChartDataTests(unittest.TestCase):
    def setUp(self):
        self.day_one = datetime(2026, 12, 13, 12).timestamp()
        self.day_two = datetime(2026, 12, 14, 12).timestamp()
        self.rows = [
            row("p1", "parent", self.day_one, "model-a", 100, 60, 30),
            row("c1", "child", self.day_one, "model-b", 50, 10, 20),
            row("p2", "parent", self.day_two, "model-a", 200, 100, 40),
            row("old", None, self.day_two, "model-c", 10, 0, 5),
        ]
        self.parents = {"child": "parent"}

    def test_three_daily_stacks_and_local_day_grouping(self):
        result = daily_usage(self.rows)
        self.assertEqual([item["day"] for item in result], ["2026-12-13", "2026-12-14"])
        first = result[0]
        self.assertEqual(first["non_cached"], 80)
        self.assertEqual(first["cached"], 70)
        self.assertEqual(first["output"], 50)
        self.assertEqual(first["total"], 200)

    def test_daily_model_usage_fills_empty_dates_and_stacks_models(self):
        result = daily_model_usage(
            self.rows, start_date="2026-12-12", end_date="2026-12-15"
        )
        self.assertEqual(
            [item["day"] for item in result],
            ["2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"],
        )
        self.assertEqual(result[0], {
            "day": "2026-12-12", "models": {}, "total": 0,
        })
        self.assertEqual(result[1]["models"], {"model-a": 130, "model-b": 70})
        self.assertEqual(result[1]["total"], 200)
        self.assertEqual(result[2]["models"], {"model-a": 240, "model-c": 15})
        self.assertEqual(result[2]["total"], 255)
        self.assertEqual(result[3]["models"], {})
        self.assertEqual(result[3]["total"], 0)

    def test_daily_model_usage_defaults_to_recorded_date_bounds(self):
        result = daily_model_usage(self.rows)
        self.assertEqual(
            [item["day"] for item in result], ["2026-12-13", "2026-12-14"]
        )
        self.assertEqual(sum(item["total"] for item in result), 455)

    def test_one_year_range_uses_365_day_window(self):
        now = datetime(2026, 12, 14, 16, 30).timestamp()
        since, until = range_bounds("近 1 年", now=now)
        expected_start = datetime(2025, 12, 15).timestamp()
        expected_end = datetime(2026, 12, 15).timestamp()
        self.assertEqual(since, expected_start)
        self.assertEqual(until, expected_end)
        self.assertEqual(range_start("近 1 年", now), expected_start)

    def test_model_ranking_uses_total_tokens(self):
        result = model_usage(self.rows)
        self.assertEqual([item["model"] for item in result], ["model-a", "model-b", "model-c"])
        self.assertEqual(result[0]["total"], 370)

    def test_source_and_filters(self):
        self.assertEqual(source_of(self.rows[1], self.parents), "子代理")
        self.assertEqual(source_of(self.rows[0], self.parents), "主会话")
        self.assertEqual(source_of(self.rows[3], self.parents), "旧记录")
        selected = filter_rows(
            self.rows,
            model="model-a",
            source="主会话",
            parents=self.parents,
        )
        self.assertEqual([item["turn"] for item in selected], ["p1", "p2"])

    def test_duplicate_turn_is_counted_once(self):
        duplicate = dict(self.rows[0])
        result = filter_rows([self.rows[0], duplicate])
        self.assertEqual(len(result), 1)
        self.assertEqual(totals(result)["total"], 130)

    def test_measured_failures_and_aborts_are_parts_of_total(self):
        base = self.rows[0]
        records = [dict(base, turn=str(i), usage_status=s)
                   for i, s in enumerate(("completed", "failed", "aborted", "unknown", None))]
        selected = filter_rows([*records, records[1]])
        usage = totals(selected)
        self.assertEqual((usage["rounds"], usage["total"], usage["cached"]), (5, 650, 300))
        day, = daily_model_usage(selected)
        self.assertEqual((day["models"], day["interrupted_turns"], day["interrupted_tokens"]),
                         ({"model-a": 650}, 2, 260))

    def test_source_unknown_for_anonymous_rows_and_child_without_family_edge(self):
        anon = dict(self.rows[0], thread_id="anon-00000", role="本机未归属")
        child = dict(self.rows[1], role="原生子代理")
        rows = [anon, child]
        self.assertEqual([r["turn"] for r in filter_rows(rows, source="来源未知")], ["p1"])
        self.assertEqual([r["turn"] for r in filter_rows(rows, source="子代理")], ["c1"])
        self.assertFalse(filter_rows(rows, source="主会话"))

    def test_incomplete_or_unverifiable_turns_are_excluded(self):
        missing_id = dict(self.rows[0], turn="")
        missing_time = dict(self.rows[0], ts=0)
        missing_counter = dict(self.rows[0])
        missing_counter.pop("total")
        invalid_counter = dict(self.rows[0], output=True)
        result = filter_rows([missing_id, missing_time, missing_counter,
                              invalid_counter, self.rows[0]])
        self.assertEqual([item["turn"] for item in result], ["p1"])
        self.assertEqual(totals(result)["total"], 130)

    def test_cached_input_is_capped_at_total_input(self):
        result = totals([row("bad-cache", "parent", self.day_one, "m", 10, 50, 5)])
        self.assertEqual(result["cached"], 10)
        self.assertEqual(result["non_cached"], 0)
        self.assertEqual(result["cache_rate"], 1.0)

    def test_unknown_quota_stays_unknown_and_zero_remaining_is_valid(self):
        self.assertIsNone(remaining_percent({"state": "unknown", "five_used": 100}, "five_used"))
        self.assertIsNone(remaining_percent({"state": "active", "five_used": None}, "five_used"))
        self.assertEqual(remaining_percent({"state": "active", "five_used": 100}, "five_used"), 0)

    def test_today_range_starts_at_local_midnight(self):
        now = datetime(2026, 12, 14, 16, 30).timestamp()
        expected = datetime(2026, 12, 14).timestamp()
        self.assertEqual(range_start("今日", now), expected)
        self.assertEqual(range_bounds("今日", now=now), (
            expected, datetime(2026, 12, 15).timestamp()
        ))

    def test_30_day_preset_uses_inclusive_local_calendar_days(self):
        now = datetime(2026, 12, 15, 3, 41).timestamp()
        since, until = range_bounds("近 30 天", now=now)
        expected_start = datetime(2026, 11, 16).timestamp()
        expected_end = datetime(2026, 12, 16).timestamp()
        self.assertEqual(since, expected_start)
        self.assertEqual(until, expected_end)
        self.assertEqual(range_start("近 30 天", now), expected_start)

        rows = [
            row(
                "before", "parent", datetime(2026, 11, 15, 23, 59).timestamp(),
                "m", 1, 0, 1,
            ),
            row("first", "parent", expected_start, "m", 1, 0, 1),
            row(
                "last", "parent", datetime(2026, 12, 15, 23, 59).timestamp(),
                "m", 1, 0, 1,
            ),
            row("after", "parent", expected_end, "m", 1, 0, 1),
        ]
        selected = filter_rows(rows, since=since, until=until)
        self.assertEqual([item["turn"] for item in selected], ["first", "last"])

    def test_seven_and_ninety_day_presets_count_today(self):
        now = datetime(2026, 12, 15, 3, 41).timestamp()
        for label, days in (("近 7 天", 7), ("近 90 天", 90)):
            with self.subTest(label=label):
                since, until = range_bounds(label, now=now)
                self.assertEqual(
                    datetime.fromtimestamp(since).date(),
                    datetime(2026, 12, 15).date() - timedelta(days=days - 1),
                )
                self.assertEqual(
                    datetime.fromtimestamp(until).date(), datetime(2026, 12, 16).date()
                )

    def test_custom_range_uses_local_midnight_and_includes_end_date(self):
        since, until = range_bounds(
            "自定义日期", start_date="2026-12-13", end_date="2026-12-14"
        )
        self.assertEqual(since, datetime(2026, 12, 13).timestamp())
        self.assertEqual(until, datetime(2026, 12, 15).timestamp())

        next_day = row(
            "next", "parent", datetime(2026, 12, 15).timestamp(),
            "model-a", 1, 0, 1,
        )
        selected = filter_rows([*self.rows, next_day], since=since, until=until)
        self.assertEqual(
            {item["turn"] for item in selected}, {"p1", "c1", "p2", "old"}
        )

    def test_custom_range_rejects_invalid_or_reversed_dates(self):
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            date_range_bounds("2026-2-13", "2026-12-14")
        with self.assertRaisesRegex(ValueError, "不能晚于"):
            date_range_bounds("2026-12-15", "2026-12-14")


if __name__ == "__main__":
    unittest.main()
