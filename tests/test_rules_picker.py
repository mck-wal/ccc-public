import unittest

from ccc.rules_picker import filter_candidates, model_candidates, parse_session_paste, session_candidates


ID1 = "12345678-1234-1234-1234-123456789abc"
ID2 = "87654321-4321-4321-4321-cba987654321"


class FakeStore:
    titles = {ID1: "晨间计划", ID2: "晨间计划"}
    catalog = {"gpt-6.2": [], "gpt-6.3": []}

    def context_rows(self):
        return [{"thread_id": ID1, "title": "晨间计划", "model": "gpt-6.2", "ts": 1765000000}]


class RulePickerTests(unittest.TestCase):
    def test_session_candidates_merge_local_context_and_disambiguators(self):
        rows = session_candidates(FakeStore())
        self.assertEqual({row["id"] for row in rows}, {ID1, ID2})
        item = next(row for row in rows if row["id"] == ID1)
        self.assertEqual(item["model"], "gpt-6.2")
        self.assertEqual(item["ts"], 1765000000)

    def test_search_matches_title_model_or_id(self):
        rows = session_candidates(FakeStore())
        self.assertEqual(len(filter_candidates(rows, "gpt-6.2", "session")), 1)
        self.assertEqual(len(filter_candidates(rows, ID2[-6:], "session")), 1)
        self.assertEqual(model_candidates(FakeStore()), ["gpt-6.2", "gpt-6.3"])

    def test_bulk_accepts_ids_official_links_and_deduplicates(self):
        url = f"https://chatgpt.com/c/{ID1}"
        self.assertEqual(parse_session_paste(f"{ID1}\n{url}\n{ID2}"), [ID1, ID2])

    def test_bulk_rejects_untrusted_or_ambiguous_links(self):
        for value in (f"https://example.com/c/{ID1}", f"https://chatgpt.com/c/{ID1}/{ID2}"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_session_paste(value)


if __name__ == "__main__":
    unittest.main()
