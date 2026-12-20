"""Bounded token accounting is independent of operational success receipts."""
import json
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

from ccc.turn_usage import UsageCursor, completed, delta, history

TS = 1_790_000_000


def event(kind, turn=None, stamp=None, **fields):
    payload = {"type": kind, **fields}
    if turn is not None:
        payload["turn_id"] = turn
    row = {"type": "event_msg", "payload": payload}
    if stamp is not None:
        row["timestamp"] = stamp
    return row


def count(total):
    return event("token_count", info={"total_token_usage": {
        "input_tokens": total - 10, "cached_input_tokens": 2, "output_tokens": 10,
        "reasoning_output_tokens": 1, "total_tokens": total}})


def read_cursor(path, **kwargs):
    rows = {}
    cursor = UsageCursor(**kwargs)
    while True:
        batch, done = cursor.advance(path, budget=107)
        rows.update(batch)
        if done:
            assert cursor.advance(path) == ({}, True)
            return rows


class TerminalTokenTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "rollout.jsonl"

    def write(self, *records):
        self.path.write_bytes(b"".join((r if isinstance(r,bytes) else json.dumps(r).encode())+b"\n"
                                       for r in records))

    def trace(self):
        self.write(count(100), event("task_started", "f"),
                   {"type": "turn_context", "payload": {"turn_id": "f", "model": "example"}},
                   count(110), count(145), count(145),
                   event("task_complete", "f", error={"message": "private failure"}, completed_at=TS),
                   event("task_complete", "f", error={"message": "repeat"}, completed_at=TS),
                   event("task_started", "a"), count(165),
                   event("turn_aborted", "a", stamp=datetime.fromtimestamp(TS+1, timezone.utc).isoformat()),
                   event("task_started", "s"), count(195),
                   event("task_complete", "s", completed_at=TS+2))

    def test_opt_in_counts_only_unique_measured_deltas_not_successful_receipts(self):
        self.trace()
        wanted = {"f": ("failed", 45), "a": ("aborted", 20), "s": ("completed", 30)}
        rows = history(self.path, TS, include_recorded=True)
        self.assertEqual({t:(r["usage_status"], r["total_tokens"]) for t,r in rows.items()}, wanted)
        self.assertEqual(rows["a"]["completed_at"], TS+1)
        self.assertEqual(rows["f"]["model"], "example")
        self.assertEqual(rows, read_cursor(self.path, include_recorded=True))
        self.assertEqual(list(history(self.path, TS+2, include_recorded=True)), ["s"])
        self.assertNotIn("private failure", repr(rows))
        self.assertEqual(set(read_cursor(self.path)), {"s"})
        self.assertEqual(set(history(self.path, TS)), {"s"})
        self.assertEqual(set(completed(self.path, TS)), {"s"})
        self.assertIsNone(delta(self.path, "f"))
        self.assertIsNone(delta(self.path, "a"))
        self.assertNotIn("usage_status", delta(self.path, "s"))

    def test_uncertain_baseline_mismatch_rollback_undated_or_no_usage_are_excluded(self):
        for records in [
            [b"-invalid-json-", event("task_started", "f"), count(900)],
            [count(100), event("task_started","other"), count(150)],
            [count(130), event("task_started","f"), count(120)],
            [count(100), event("task_started","f"), event("token_count",info=None)],
            [count(100), event("task_started","f"), count(120), event("task_started","overlap"), count(150)],
        ]:
            with self.subTest(path="counter",records=records):
                self.write(*records, event("task_complete","f",completed_at=TS,error="failed"))
                self.assertEqual(history(self.path,0,include_recorded=True),{})
                self.assertEqual(read_cursor(self.path,include_recorded=True),{})
        for stamp in (None,"not-a-clock","2026-09-08T22:00:00",True):
            with self.subTest(stamp=stamp):
                self.write(count(100),event("task_started","a"),count(120),event("turn_aborted","a",stamp=stamp))
                self.assertEqual(read_cursor(self.path,include_recorded=True),{})
                self.assertEqual(history(self.path,0,include_recorded=True),{})

    def test_standalone_error_without_terminal_evidence_does_not_close_turn(self):
        self.write(count(100), event("task_started", "f"), count(145),
                   event("error", "f", message="may retry", completed_at=TS))
        self.assertEqual(history(self.path, 0, include_recorded=True), {})

    def test_large_tool_outputs_do_not_erase_measured_work_but_unknown_gaps_do(self):
        stamp = "2026-12-19T00:42:18Z"
        output = {"type": "function_call_output", "output": ("[ ] } \\" * 290)}
        sample = json.dumps({"timestamp":stamp,"ordinal":17,"type":"response_item","payload":output}).encode()
        failure = event("task_complete", "f", error={"message":"oops"}, completed_at=TS)
        with patch("ccc.turn_usage._LIMIT", 512):
            for blob, expected in (
                (sample, 45),
                (sample[:-1] + b', "metadata": {"source":"runtime"}}', 45),
                (sample.replace(b'"response_item"', b'"event_msg"').replace(
                    b'"function_call_output"', b'"item_completed"'), 45),
                (sample.replace(b'"response_item"', b'"event_msg"').replace(
                    b'"function_call_output"', b'"token_count"'), None),
                (sample.replace(b'"ordinal": 17, ', b''), 45),
                (sample[:-1] + b', "type":"event_msg"}', None),  # unrecognized outer fields
                (sample[:-2], None),  # incomplete envelope
                (sample.replace(b'"response_item"', b'"event_msg"', 1), None),
                (b"garbled" + sample, None),
            ):
                with self.subTest(expected=expected, length=len(blob)):
                    self.write(count(100), event("task_started","f"), blob, count(145), failure)
                    rows=history(self.path, TS, include_recorded=True)
                    self.assertEqual(rows, read_cursor(self.path, include_recorded=True))
                    self.assertEqual(rows.get("f", {}).get("total_tokens"), expected)

    def test_compressed_and_plain_are_identical_for_both_modes(self):
        try:
            from compression import zstd
        except ImportError:
            self.skipTest("requires Python with compression.zstd")
        self.trace()
        zipped = self.path.with_suffix(".jsonl.zst")
        zipped.write_bytes(zstd.compress(self.path.read_bytes()))
        for mode in (True,False):
            self.assertEqual(history(self.path, TS, include_recorded=mode),
                             history(zipped, TS, include_recorded=mode))


if __name__ == "__main__":
    unittest.main()
