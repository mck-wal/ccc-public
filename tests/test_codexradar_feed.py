import unittest
from ccc.codexradar_feed import parse, extract_signals
from ccc.radar_ui import calendar_view, present
from ccc.reset_radar_core import radar_forecast

PAGE='''
<section id="quota-reset-status"><article data-qr-track="hard_reset" data-qr-state="scheduled">
<strong class="qr-track-headline">Reset expected soon</strong><p class="qr-track-detail">Time not verified</p></article></section>
<section id="reset-ledger"><ol><li data-ledger-event="x:12345678" data-ledger-kind="direct" data-date-basis="confirmation">
<details><summary><time datetime="2026-12-12">December 12</time><span class="qr-confirm">Official</span>
<span class="qr-ledger-title">Reset complete</span></summary><div class="qr-ledger-body">Actual arrival unknown.
<a href="https://x.com/thsottiaux/status/12345678">Original</a></div></details></li>
<li data-ledger-event="stationmaster:card" data-ledger-kind="card" data-date-basis="ledger">
<time datetime="2026-11-02"></time><span class="qr-ledger-title">Reset card</span></li></ol></section>
'''

class CodexRadarFeed(unittest.TestCase):
    def test_separate_sources_and_dates(self):
        ledger, current=parse(PAGE)
        self.assertEqual(len(ledger),2)
        self.assertEqual([r['kind'] for r in ledger],['automatic','banked'])
        self.assertFalse(ledger[0]['official'])
        self.assertIsNone(ledger[0]['confirmed_at'])
        v=present({'events':ledger+current})
        self.assertEqual(v['rows'][0]['time'],'2026-12-12')
        self.assertEqual(v['rows'][0]['source'],'第三方')
        self.assertIn('thsottiaux',v['rows'][0]['url'])
        self.assertIn('未独立核实',v['notice'])
        self.assertEqual(len(v['rows']),2)
        self.assertIsNone(radar_forecast(ledger)['7d']['probability'])

    def test_structure_must_exist(self):
        with self.assertRaises(ValueError):
            parse('<html><h1>Access denied</h1></html>')

    def test_true_preview_has_separate_local_calendar_date(self):
        def post(key,text):
            return ('<li class="reset-tibo-post" data-tibo-post-id="'+key+'" data-reset-relevance="direct">'
                    '<time datetime="2026-12-01T06:13:50+00:00"></time>'
                    '<p class="reset-tibo-post-preview"><b>Preview</b>'+text+'</p></li>')
        rs=extract_signals(post("2127647342405054646","Global reset tomorrow around 4pm PST.")
             +post("2127647342405054647","Reset landed.")
             +post("2127647342405054648","Banked reset is online"))
        self.assertEqual(len(rs),1)
        e=rs[0]
        self.assertEqual(e["precision"],"approximate")
        today,days,last,nxt=calendar_view({"events":rs},now=e["published_at"])
        self.assertEqual(days[today][0][0],"preview")
        self.assertNotEqual(today,next(k for k,v in days.items() if v[0][0]=="expected"))
        self.assertEqual(nxt,e)
        self.assertIsNone(calendar_view({"events":rs},now=e["starts_at"]+3600)[3])
