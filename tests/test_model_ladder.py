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
        for key, spec in ladder.SOURCES.items():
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


if __name__ == "__main__":
    unittest.main()
