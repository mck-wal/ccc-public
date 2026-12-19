"""Offline, non-interactive unit tests only. No model, network, UI or live DB."""
import io
import time
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from ccc import reset_radar_core as r

LINK="https://learn.chatgpt.com/docs/changelog#reset-42"
T=int(datetime(2026,12,17,19,0,tzinfo=timezone.utc).timestamp())


class ExtractTest(unittest.TestCase):
    def rows(self, s, **kw):
        return r.classify("Codex",s,LINK,T,**kw)
    def test_default_scope_unknown(self):
        row,=self.rows("We will reset all Codex usage limits at 2026-12-18 09:00 UTC.")
        self.assertEqual((row["status"],row["kind"],row["scope"]),("announced","automatic","未说明"))
        self.assertEqual(row["starts_at"],T+14*3600)
    def test_relative_time(self):
        row,=self.rows("Global reset tomorrow around 4pm PST.")
        self.assertEqual((row["precision"],row["starts_at"]),("approximate",int(datetime(2026,12,19,tzinfo=timezone.utc).timestamp())))
        row,=self.rows("Global reset tomorrow around 4pm PST.", exact_publication=False)
        self.assertIsNone(row["starts_at"])
        row,=self.rows("Global reset tomorrow.")
        self.assertEqual(row["precision"],"unspecified")
    def test_explicit_range_day(self):
        row,=self.rows("Global reset scheduled for 2026-12-20 UTC.")
        self.assertEqual(row['ends_at']-row['starts_at'],86400)
    def test_negative_cases(self):
        for s in ["Could a global reset land tomorrow?","No global reset tomorrow.",
                  "Your usage resets every five hours.","If eligible, your automatic reset will be applied.",
                  "Added support for automatic reset tomorrow.","How to use banked resets.",
                  "A full reset is a feature.", "Global reset tomorrow?","Resolved a model incident."]:
            with self.subTest(s=s): self.assertEqual(self.rows(s),[])
    def test_relative_with_bad_hour(self):
        row,=self.rows("Global reset tomorrow around 29pm PST.")
        self.assertIsNone(row['starts_at'])
    def test_explicit_completion_does_not_imply_delivery(self):
        row,=self.rows("The global reset has completed.")
        self.assertEqual(row['confirmed_at'],T)
        self.assertIsNone(row['starts_at'])
    def test_banked_not_refill(self):
        row,=self.rows("Added rate-limit reset banking for Plus and Pro users, including one free reset at launch.")
        self.assertEqual((row['kind'],row['scope']),('banked','Plus、Pro'))
    def test_cancel(self):
        row,=self.rows("The global reset was cancelled.")
        self.assertEqual(row['status'],'cancelled')
    def test_trust(self):
        for u in ['https://learn.chatgpt.com.example/a','http://openai.com/','https://x@openai.com/a','https://openai.com:82/a']:
            self.assertFalse(r.official_url(u))
    def test_bounded_feed_and_date_precision(self):
        d=b"<rss><channel><item><title>Global reset tomorrow around 4pm PST.</title><link>https://openai.com/reset</link><pubDate>Thu, 17 Dec 2026 00:00:00 GMT</pubDate></item></channel></rss>"
        ev,=r._feed_items(io.BytesIO(d))
        self.assertEqual(ev['published_precision'],'day')
        self.assertIsNone(ev['starts_at'])
    def test_malformed_feed_fails(self):
        for data in [b'<!DOCTYPE rss><rss></rss>',b'<html>captcha</html>',b'<rss/>']:
            with self.assertRaises(ValueError): list(r._feed_items(io.BytesIO(data)))
    def test_source_failure_retains_reason_not_fake_success(self):
        with patch.object(r,'build_opener',side_effect=OSError("offline")):
            ev,st=r._fetch_official()
        self.assertEqual(ev,[]); self.assertIn("未同步",next(iter(st.values())))

class HistoryTest(unittest.TestCase):
    def test_merge_dedup_revision_and_no_removal(self):
        row=r.classify('','Global reset tomorrow.',LINK,T)[0]
        revoked=dict(row,status='cancelled',revision_at=T+2)
        self.assertEqual(r.merge_events([row],[revoked,row]),[revoked])
        self.assertEqual(r.merge_events([revoked],[]),[revoked])
    def test_unverified_competitor_cannot_override(self):
        row=r.classify('','Global reset tomorrow.',LINK,T)[0]
        false=dict(row,official=False,status='confirmed',confirmed_at=T+1)
        self.assertEqual(r.merge_events([row],[false]),[row])
    def test_forecast_no_false_percent(self):
        p=r.radar_forecast([],now=T)
        self.assertTrue(all(v['probability'] is None and v['samples']==0 for v in p.values()))
    def test_coverage_nothing_in_future_and_resets_not_cards(self):
        e=T//r.DAY; days=[datetime.fromtimestamp(d*r.DAY,r.UTC).date() for d in range(e-90,e+90)]
        ev=[dict(id=str(i),kind='banked',official=True,status='confirmed',confirmed_at=(e-i)*r.DAY,published_at=(e-i)*r.DAY) for i in range(1,40)]
        p=r.radar_forecast(ev,coverage_days=days,now=T)
        self.assertEqual(p['24h']['samples'],83)
        self.assertEqual(p['24h']['positives'],0)
        self.assertLessEqual(p['7d']['samples'],12)
    def test_forecast_calibration_on_predictable_fixture(self):
        e=T//r.DAY; days=[datetime.fromtimestamp(d*r.DAY,r.UTC).date() for d in range(e-600,e)]
        ev=[]
        for i in range(600):
            d=e-600+i
            if i%40<16:
                ts=d*r.DAY+3600
                ev.append(dict(id=str(i),kind='automatic',official=True,status='confirmed',confirmed_at=ts,published_at=ts))
        p=r.radar_forecast(ev,coverage_days=days,now=T)['24h']
        self.assertIsNotNone(p['probability']); self.assertLess(p['model_brier'],p['baseline_brier'])
        self.assertTrue(0<p['probability']<1)
    def test_no_target_leakage_from_future_import(self):
        e=T//r.DAY; days=[datetime.fromtimestamp(d*r.DAY,r.UTC).date() for d in range(e-90,e)]
        ev=[dict(id='x',kind='automatic',official=True,status='confirmed',published_at=T-6*r.DAY,confirmed_at=T-6*r.DAY,first_known_at=T+r.DAY)]
        self.assertEqual(r.radar_forecast(ev,coverage_days=days,now=T)['24h']['positives'],0)
