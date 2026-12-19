import unittest
from datetime import datetime, timedelta, timezone
from ccc.observatory_feed import parse
from ccc.radar_ui import calendar_view
from ccc.reset_radar import event_time
from ccc.reset_radar_core import corroborate

def page(text, hour="4pm"):
    return '''
    <div aria-label="Within 24h" aria-valuenow="87"></div>
    <div aria-label="Within 48h" aria-valuenow="93"></div>
    <span>Last updated: </span><span><time dateTime="2026-12-19T08:55:12Z"></time></span>
    <section aria-labelledby="tibo-activity-heading">
    <blockquote>'''+text+'''</blockquote>
    <dt>Posted</dt><dd><time dateTime="2026-12-19T05:41:43Z"></time></dd>
    <a href="https://x.com/thsottiaux/status/2134162240869916889">Source</a></section>'''

class ObservatoryTests(unittest.TestCase):
    def test_cross_zone_notice_is_cutoff_not_arrival(self):
        data=parse(page("Reset landing tomorrow by 4pm PST."))
        odds,notice=data
        self.assertEqual(odds['values'],{"24h":87,"48h":93})
        self.assertFalse(notice["official"])
        self.assertTrue(notice["public_quote"])
        at=datetime.fromtimestamp(notice['ends_at'],timezone(timedelta(hours=8)))
        self.assertEqual(at.isoformat(),"2026-12-20T08:00:00+08:00")
        self.assertIn("08:00 前",event_time(notice))
        today,days,_,next_=calendar_view({"events":data},now=notice["published_at"]+1)
        self.assertIn("20日 上午 08:00前",days[today][0][1])
        self.assertIn("08:00前",days[today+timedelta(days=1)][0][1])
        self.assertEqual(next_,notice)
        self.assertIsNone(calendar_view({"events":data},now=notice['ends_at']+1)[3])

    def test_hypothetical_or_card_not_an_announced_reset(self):
        for text in ("Maybe reset landing tomorrow by 4pm PST.","Banked reset landing tomorrow by 4pm PST.",
                     "Reset landed.", "Reset landing tomorrow by 4pm."):
            with self.subTest(text=text):
                self.assertEqual([e["kind"] for e in parse(page(text))],["forecast"])

    def test_invalid_odds_not_reported(self):
        s=page("Reset landed.").replace('aria-valuenow="87"','aria-valuenow="105"')
        self.assertEqual(parse(s),[])

    def test_cross_check_never_duplicates_and_hides_conflicts(self):
        rows=parse(page("Reset landing tomorrow by 4pm PST."))
        notice=rows[-1]
        same=dict(notice,source_url="https://nextreset.org/tibo-updates/")
        good=corroborate(rows,[same])
        self.assertEqual(len(good),2)
        self.assertTrue(good[-1]["cross_checked"])
        bad=corroborate(rows,[dict(same,ends_at=same["ends_at"]+3600)])
        self.assertTrue(bad[-1]["source_conflict"])
        self.assertIsNone(calendar_view({"events":bad},now=notice["published_at"])[3])
