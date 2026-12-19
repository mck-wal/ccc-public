import unittest

from ccc.account_stats import account_label, combine_usage, select_usage, stats_ranking


class AccountStatsTests(unittest.TestCase):
    def test_two_accounts_and_unknown_owner(self):
        rows = [
            {"turn": "t1", "thread_id": "one", "total": 12},
            {"turn": "t2", "thread_id": "two", "total": 30},
            {"turn": "t3", "thread_id": "missing", "total": 5},
        ]
        combined = combine_usage(rows, {"one": "a" * 16, "two": "b" * 16})
        self.assertEqual([row["account_key"] for row in combined], ["a" * 16, "b" * 16, ""])
        ranking = stats_ranking(combined, "a" * 16)
        self.assertEqual([row["total"] for row in ranking], [30, 12, 5])
        self.assertEqual(ranking[1]["account_label"], "当前账号 · …aaaa")
        self.assertEqual(ranking[0]["account_label"], "账号 · …bbbb")
        self.assertNotIn("a" * 16, account_label("a" * 16, "a" * 16))

    def test_store_turn_wins_and_unknown_stays_unassigned(self):
        raw = [{"turn": "same", "thread_id": "known", "total": 8},
               {"turn": "unknown", "thread_id": "other", "total": 2}]
        extra = [{"turn": "same", "account_key": "b" * 16, "total": 900},
                 {"turn": "extra", "account_key": "b" * 16, "total": 3},
                 {"turn": "extra", "account_key": "c" * 16, "total": 4}]
        combined = combine_usage(raw, {"known": "a" * 16}, extra)
        self.assertEqual([row["turn"] for row in combined], ["same", "unknown", "extra"])
        self.assertEqual(combined[0]["total"], 8)
        self.assertEqual(combined[1]["account_key"], "")
        self.assertEqual([row["turn"] for row in select_usage(combined, "")], ["unknown"])
        self.assertEqual(len(select_usage(combined, "*")), 3)


if __name__ == "__main__":
    unittest.main()
