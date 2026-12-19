import json
import unittest

from tests import test_follow as base
from ccc.follow import collect,view


class FollowBatch(unittest.TestCase):
    setUp = base.Follow.setUp

    def _turn(self, turn_id, total, stamp, completed_at):
        values = dict(input_tokens=total - 12, cached_input_tokens=20,
                      output_tokens=12, reasoning_output_tokens=5,
                      total_tokens=total)
        return [(stamp, dict(type="task_started", turn_id=turn_id)),
                (stamp, dict(type="token_count", info={"total_token_usage": values})),
                (stamp, dict(type="task_complete", turn_id=turn_id,
                             completed_at=completed_at))]

    def _write(self, events):
        lines = (json.dumps(dict(type="event_msg", timestamp=stamp, payload=payload))
                 for stamp, payload in events)
        self.file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_collects_batch_once_and_tracks_new_activity(self):
        events = self._turn("one", 62, "2026-12-12T11:00:00Z", base.WHEN)
        events += self._turn("two", 100, "2026-12-12T11:01:00Z", base.WHEN + 60)
        self._write(events)
        collect(self.s, self.watch, "owner", base.WHEN + 10)
        expected = [38, 62]
        self.assertEqual(sorted(r["total"] for r in self.s.usage_rows()), expected)
        collect(self.s, self.watch, "owner", base.WHEN + 20)
        self.assertEqual(sorted(r["total"] for r in self.s.usage_rows()), expected)
        events.append(("2026-12-12T11:02:00Z",
                       dict(type="task_started", turn_id="pending")))
        self._write(events)
        collect(self.s, self.watch, "owner", base.WHEN + 30)
        self.assertEqual(sorted(r["total"] for r in self.s.usage_rows()), expected)
        row, = view(self.s)
        self.assertEqual(row["ts"], base.WHEN + 120)

    def test_backfills_earlier_turn_when_latest_was_recorded(self):
        latest = self._turn("two", 100, "2026-12-12T11:01:00Z", base.WHEN + 60)
        self._write(latest)
        collect(self.s, self.watch, "owner", base.WHEN + 10)
        self.assertEqual([r["total"] for r in self.s.usage_rows()], [100])
        earlier = self._turn("one", 62, "2026-12-12T11:00:00Z", base.WHEN)
        self._write(earlier + latest)
        collect(self.s, self.watch, "owner", base.WHEN + 20)
        self.assertEqual(sorted(r["total"] for r in self.s.usage_rows()), [38, 62])
