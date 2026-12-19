import unittest
from datetime import datetime, timezone
from ccc.aisentry_feed import parse
from ccc.radar_ui import merge_calendar_history
from ccc.reset_radar_core import corroborate

NOW=datetime(2026,12,19,9,30,tzinfo=timezone.utc)
POST="2134162240869916889"
def item(kind="usage_reset", tool="codex", bound="2026-12-20T00:00:00Z"):
    return dict(id=POST,tool=tool,type=kind,stage="scheduled",scope="All",
                posts=[dict(role="announce",url="https://x.com/thsottiaux/status/"+POST,
                            text="Reset landing tomorrow by 4pm PST.",at="2026-12-19T05:41:43Z")],
                announcedAt="2026-12-19T05:41:43Z",
                forecast=dict(at=bound,bound="before",assumedZone=False))

class AISentry(unittest.TestCase):
    def test_reads_codex_only_and_cross_checks_exact_cutoff(self):
        data=dict(events=[item(),item(tool="antigravity"),item(bound="2026-12-20T01:00:00Z")])
        rows,bad=parse(data,now=NOW)
        self.assertEqual((len(rows),bad),(1,1))
        self.assertEqual(rows[0]["ends_at"],1797724800)
        self.assertFalse(rows[0]["official"])
        old=dict(rows[0],source_name="Reset Observatory",source_labels=["Reset Observatory","NextReset"])
        merged=corroborate([old],rows)
        self.assertEqual(len(merged),1)
        self.assertEqual(len(merged[0]["source_labels"]),3)

    def test_history_merge_needs_kind_date_and_original_evidence(self):
        first=dict(id="codexradar:x:12345678",kind="automatic",status="confirmed",
                   date_label="2026-12-19",source_name="CodexRadar")
        same=dict(first,id="aisentry:history:12345678",round_key="12345678",source_name="AI 哨兵")
        other=dict(same,id="aisentry:history:87654321",round_key="87654321")
        unrelated=dict(same,kind="banked")
        rows=merge_calendar_history([same,first,other,unrelated])
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[0]["source_labels"],["CodexRadar","AI 哨兵"])
