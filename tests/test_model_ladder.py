import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from ccc import model_ladder as ladder


def _zip(missing=None, bad=False):
    dst = io.BytesIO()
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for key, spec in ladder.EPOCH_SOURCES.items():
            if key == missing:
                continue
            buf = io.StringIO()
            w = csv.writer(buf)
            if key == "epoch_eci":
                w.writerow(["Model","Display name","eci","date","Organization","eci_ci_low","eci_ci_high"])
                w.writerow(["A","Alpha",174.75,"2026-12-11","Vendor",170.83,179.36])
            else:
                w.writerow(["id","Model version","Organization","mean_score","Started at","stderr"])
                w.writerow(["same","a_max","Vendor",.67,"2026-12-19T01:22:00Z",.02])
                w.writerow(["same","a_max","Vendor",.71 if bad else .67,"2026-12-19T01:22:00Z",.02])
                w.writerow(["other","a_low","Vendor",.63,"2026-12-18T01:22:00Z",.03])
                w.writerow(["bad","poison","Vendor","NaN","yes",0])
            z.writestr(spec["file"], buf.getvalue())
    return dst.getvalue()


class LadderTests(unittest.TestCase):
    def test_same_id_collapses_but_efforts_stay_separate(self):
        data = ladder.parse_archive(_zip())["tracks"]
        track = data["epoch_mirrorcode"]
        self.assertEqual([r["score"] for r in track["rows"]], [67,63])
        self.assertEqual([r["effort"] for r in track["rows"]], ["max","low"])
        self.assertEqual(track["rows"][0]["stderr_pct"], 2)
        self.assertEqual(track["newest_date"], "2026-12-19")
        self.assertEqual(track["date_kind"], "测试日期")
        self.assertEqual([r["tier"] for r in track["rows"]], ["S","S"])
        self.assertIsNone(track["rows"][0]["seconds_per_task"])
        self.assertIsNone(track["rows"][0]["run_cost_usd"])

    def test_index_scale_not_percent(self):
        track = ladder.parse_archive(_zip())["tracks"]["epoch_eci"]
        self.assertEqual(track["rows"][0]["score"],174.75)
        self.assertEqual(track["rows"][0]["ci_high"],179.36)
        self.assertEqual(track["rows"][0]["date"],"2026-12-11")
        self.assertEqual(track["axis_max"],200)
        self.assertEqual(track["date_kind"],"发布日期")

    def test_reject_malformed_partial_and_conflicting_feed(self):
        for raw in (b"not a zip", _zip(missing="epoch_gpqa"), _zip(bad=True)):
            with self.subTest(length=len(raw)), self.assertRaises(ladder.FeedError):
                ladder.parse_archive(raw)

    def test_old_cache_survives_errors_and_all_tabs_share_one_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "ladder.json"
            calls = []
            def fetch():
                calls.append(True)
                return _zip()
            ladder.refresh("epoch_gpqa", path=cache, fetch=fetch)
            old = cache.read_bytes()
            self.assertEqual(ladder.load_cached("epoch_eci", path=cache)["rows"][0]["score"],174.75)
            self.assertEqual(len(calls),1)
            with self.assertRaises(ladder.FeedError):
                ladder.refresh(path=cache, fetch=lambda: b"<html>Oops</html>")
            self.assertEqual(cache.read_bytes(), old)

    def test_corrupt_cache_falls_back_without_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ladder,"_download",side_effect=AssertionError):
            path = Path(tmp) / "broken.json"
            path.write_text(json.dumps({"version":1,"tracks":{"epoch_eci":{"rows":[None]}}}))
            snapshot = ladder.load_cached("epoch_eci",path=path)
            self.assertEqual(snapshot["source"], "epoch_eci")
            self.assertIn("Epoch AI",snapshot["attribution"])
            self.assertTrue(snapshot["rows"])


class ArenaSnapshotTests(unittest.TestCase):
    def raw(self,i,total=101,day="2098-01-01"):
        return {"row":{"model_name":f"M{i}", "organization":"Test","category":"creative_writing",
                       "rank":max(1,i), "rating":1500-i/2, "rating_lower":1490-i/2,
                       "rating_upper":1510-i/2,"vote_count":13+i,"leaderboard_publish_date":day}}

    def feed(self, mutate=None, total=101):
        from urllib.parse import parse_qs,urlsplit
        def read(url,timeout):
            parts=urlsplit(url);self.assertEqual(parts.netloc,"datasets-server.huggingface.co")
            q=parse_qs(parts.query)
            self.assertEqual(q["config"],["text"]);self.assertEqual(q["split"],["latest"])
            self.assertEqual(q["where"],['"category"=\'creative_writing\''])
            self.assertGreater(timeout,0);start=int(q["offset"][0])
            page=dict(partial=False,num_rows_total=total,rows=[self.raw(i) for i in range(start,min(start+100,total))])
            if mutate:mutate(start,page)
            return page
        return read

    def test_offline_all_five_and_public_dates(self):
        with tempfile.TemporaryDirectory() as root, patch.object(ladder,"_arena_page",side_effect=AssertionError):
            for src in ladder.SOURCES:
                b=ladder.load_cached(src,path=Path(root)/"absent")
                self.assertEqual(b["source"],src);self.assertTrue(b["rows"])
                if src.startswith("arena_"):
                    self.assertGreater(len(b["rows"]),100);self.assertEqual(b["unit"],"rating")
                    self.assertEqual(b["data_url"],ladder.ARENA_DATA_URL)
                    self.assertEqual(len({r["date"] for r in b["rows"]}),1)
                    self.assertEqual(b["rows"][0]["rank"],1)

    def test_all_pages_fetched_and_source_rank_ties_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"arena.json"
            data=ladder.refresh("arena_writing",path=path,fetch=self.feed())
            self.assertEqual(ladder.load_cached("arena_writing",path=path),data)
            self.assertEqual(len(data["rows"]),101)
            self.assertEqual([r["rank"] for r in data["rows"][:3]], [1,1,2])
            self.assertGreater(data["rows"][0]["score"],100)
            self.assertEqual(data["rows"][1]["votes"],14)

    def test_single_timeout_retries_exact_page_but_never_retries_http_rejection(self):
        from urllib.error import HTTPError, URLError
        incoming = self.feed(total=1)
        calls = []
        def once(url,timeout):
            calls.append(url)
            if len(calls)==1:raise URLError(TimeoutError())
            return incoming(url,timeout)
        self.assertEqual(len(ladder.fetch_arena("arena_writing",fetch=once)["rows"]),1)
        self.assertEqual(len(calls),2);self.assertEqual(calls[0],calls[1])
        for status in (403,429):
            calls.clear()
            def fail(url,_):
                calls.append(url);raise HTTPError(url,status,"refused",{},None)
            with self.assertRaises(HTTPError):ladder.fetch_arena("arena_writing",fetch=fail)
            self.assertEqual(len(calls),1)

    def test_per_source_cache_and_older_seed(self):
        paths={ladder.cache_path(s) for s in ladder.SOURCES}
        self.assertEqual(len(paths),3)
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"arena.json"
            new=ladder.refresh("arena_writing",path=path,fetch=self.feed())
            prev=path.read_bytes()
            def outdated(_,page):
                for item in page['rows']:item["row"]["leaderboard_publish_date"]="2000-01-01"
            with self.assertRaises(ladder.FeedError):
                ladder.refresh("arena_writing",path=path,fetch=self.feed(outdated))
            self.assertEqual(prev,path.read_bytes())
            self.assertEqual(ladder.load_cached("arena_writing",path=path),new)

    def test_updates_midflight_and_partial_wrong_class_duplicate_never_replace(self):
        bad = [lambda p:p.update(num_rows_total=102), lambda p:p.update(rows=[]),
               lambda p:p.update(partial=True),lambda p:p["rows"][0]["row"].update(model_name="M0"),
               lambda p:p["rows"][0]["row"].update(leaderboard_publish_date="2098-01-02"),
               lambda p:p["rows"][0]["row"].update(category="overall"),
               lambda p:p["rows"][0]["row"].update(rank=False),
               lambda p:p["rows"][0].update(truncated_cells=["rating"])]
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"arena.json"
            ladder.refresh("arena_writing",path=path,fetch=self.feed())
            previous=path.read_bytes()
            for fn in bad:
                with self.subTest(fn=fn),self.assertRaises(ladder.FeedError):
                    ladder.refresh("arena_writing",path=path,fetch=self.feed(lambda start,p:fn(p) if start else None))
                self.assertEqual(previous,path.read_bytes())


if __name__ == "__main__":
    unittest.main()
