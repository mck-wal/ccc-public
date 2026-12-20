import unittest
from datetime import datetime, timezone
from ccc.aisentry_feed import parse
from ccc.radar_spacing import public_reset_spacing_90d

NOW = 1_798_000_000
DAY = 86400


def row(key, stamp, **extras):
    return dict({"id": key, "kind": "automatic", "status": "confirmed", "completed_at": stamp}, **extras)


class RadarSpacingTests(unittest.TestCase):
    def test_adjacent_interval_mean_inside_window_inclusive(self):
        rows = [row("now", NOW), row("outside", NOW - 90*DAY-1), row("first", NOW-90*DAY),
                row("middle", NOW-2*DAY), row("future", NOW+1)]
        stat = public_reset_spacing_90d(rows, NOW)
        self.assertEqual((3, 2, 45*DAY, "约 45 天"), (stat.events, stat.gaps, stat.average_seconds, stat.caption))

    def test_no_guessed_occurrence_from_announcements_or_local_windows(self):
        rows = [row("banked", NOW, kind="banked"), row("ad", NOW, status="announced"),
                row("conflict", NOW, source_conflict=True), row("current", NOW, current=True),
                row("local", NOW, kind="local"), row("regular", NOW, kind="regular"),
                {"id":"codexradar:x:12345678","kind":"automatic","status":"confirmed",
                 "source_name":"CodexRadar","observed_at":NOW,"date_label":"2026-12-20"},
                dict(id="official:message",kind="automatic",status="confirmed",confirmed_at=NOW),
                row("bad", float("nan")), row("string", str(NOW)), row("bool", True), None]
        stat = public_reset_spacing_90d(rows, NOW)
        self.assertEqual((0, 0, None,"样本不足"),(stat.events,stat.gaps,stat.average_seconds,stat.caption))
        self.assertIsNone(public_reset_spacing_90d(rows+[row("ok", NOW)], NOW).average_seconds)

    def test_dedupe_round_and_do_not_merge_distinct_same_day_events(self):
        rows = [row("one", NOW-3*3600, round_key="123456"), row("mirror",NOW-3*3600,round_key="123456"),
                row("two",NOW-3600),row("ambig",NOW,round_key="456789"), row("mix",NOW-1,round_key="456789")]
        stat = public_reset_spacing_90d(rows, NOW)
        self.assertEqual((2, 1, "约 2 小时"),(stat.events,stat.gaps,stat.caption))

    def test_cross_source_link_dedupe_preserves_completion_not_midnight(self):
        day = "2026-12-20"
        a = row("codexradar:one", None, date_label=day, source_name="CodexRadar",
                observed_at=NOW-DAY, linked_posts=["12345678"])
        b = row("aisentry:history:two", NOW, date_label=day, source_name="AI 哨兵",
                original_url="https://x.com/OpenAI/status/12345678")
        other = row("other", NOW-2*3600)
        for old in (a,dict(a,completed_at=NOW)):
            stat = public_reset_spacing_90d([b,old,other], NOW)
            self.assertEqual((2,"约 2 小时"),(stat.events,stat.caption))
        self.assertEqual(1, public_reset_spacing_90d([dict(a,completed_at=NOW-1),b,other],NOW).events)

    def test_real_adapter_history_and_old_cache(self):
        at=datetime.fromtimestamp(NOW,timezone.utc)
        rows,_=parse({"events":[dict(id="12345678",tool="codex",type="usage_reset",
                         stage="completed",completedAt=at.isoformat())]},now=at)
        legacy=dict(rows[0]);legacy.pop("completed_at")
        a=public_reset_spacing_90d(rows+[legacy,row("other",NOW-3*DAY-4*3600)],NOW)
        self.assertEqual((2, "约 3 天 4 小时"),(a.events,a.caption))
