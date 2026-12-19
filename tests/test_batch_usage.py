import json
import tempfile
import unittest
from pathlib import Path

from ccc.turn_usage import completed

BASE = 1_790_000_000


def _event(payload):
    return {"type": "event_msg", "payload": payload}


def _token_count(total_tokens):
    return _event(
        {
            "type": "token_count",
            "info": {
                "total_token_usage": {
                    "input_tokens": total_tokens - 20,
                    "cached_input_tokens": 5,
                    "output_tokens": 20,
                    "reasoning_output_tokens": 3,
                    "total_tokens": total_tokens,
                }
            },
        }
    )


def _started(turn_id):
    return _event({"type": "task_started", "turn_id": turn_id})


def _completed(turn_id, completed_at):
    return _event(
        {
            "type": "task_complete",
            "turn_id": turn_id,
            "completed_at": BASE + completed_at,
        }
    )


class CompletedUsageTests(unittest.TestCase):
    def read_events(self, events, trailing_text=None, since=0):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            with path.open("w", encoding="utf-8") as stream:
                for event in events:
                    stream.write(json.dumps(event) + "\n")
                if trailing_text is not None:
                    stream.write(trailing_text)
            return {tid: {"total_tokens": row["total_tokens"], "completed_at": row["completed_at"]-BASE}
                    for tid,row in completed(path, BASE+since).items()}

    def test_since_filter_keeps_preceding_cumulative_baseline(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("before-since"),
                _token_count(130),
                _completed("before-since", 90),
                _started("after-since"),
                _token_count(175),
                _completed("after-since", 110),
            ],
            since=100,
        )

        self.assertEqual(
            result,
            {"after-since": {"total_tokens": 45, "completed_at": 110}},
        )

    def test_cumulative_counter_rollback_excludes_the_turn(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("rolled-back"),
                _token_count(90),
                _completed("rolled-back", 110),
            ]
        )

        self.assertEqual(result, {})

    def test_final_unfinished_turn_is_excluded(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("unfinished"),
                _token_count(125),
            ]
        )

        self.assertEqual(result, {})

    def test_completion_with_mismatched_turn_id_is_excluded(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("started-id"),
                _token_count(125),
                _completed("different-id", 110),
            ]
        )

        self.assertEqual(result, {})

    def test_first_failed_turn_preserves_cumulative_baseline(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("failed"),
                _event(
                    {
                        "type": "task_complete",
                        "turn_id": "failed",
                        "error": {"message": "failed"},
                    }
                ),
                _started("success"),
                _token_count(130),
                _completed("success", 110),
            ]
        )

        self.assertEqual(
            result,
            {"success": {"total_tokens": 30, "completed_at": 110}},
        )

    def test_consecutive_empty_turns_preserve_cumulative_baseline(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("failed"),
                _event(
                    {
                        "type": "task_complete",
                        "turn_id": "failed",
                        "error": {"message": "failed"},
                    }
                ),
                _started("aborted"),
                _event(
                    {
                        "type": "turn_aborted",
                        "turn_id": "aborted",
                        "info": None,
                    }
                ),
                _started("success"),
                _token_count(145),
                _completed("success", 120),
            ]
        )

        self.assertEqual(
            result,
            {"success": {"total_tokens": 45, "completed_at": 120}},
        )

    def test_mismatched_error_completion_invalidates_active_turn(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("active"),
                _event(
                    {
                        "type": "task_complete",
                        "turn_id": "different-id",
                        "error": {"message": "failed"},
                    }
                ),
                _token_count(125),
                _completed("active", 110),
            ]
        )

        self.assertEqual(result, {})

    def test_counter_rollback_after_empty_turn_still_excludes_turn(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("empty"),
                _event(
                    {
                        "type": "task_complete",
                        "turn_id": "empty",
                        "error": {"message": "failed"},
                    }
                ),
                _started("rolled-back"),
                _token_count(90),
                _completed("rolled-back", 120),
            ]
        )

        self.assertEqual(result, {})

    def test_truncated_final_line_does_not_erase_completed_turn(self):
        result = self.read_events(
            [
                _token_count(100),
                _started("complete"),
                _token_count(125),
                _completed("complete", 110),
            ],
            trailing_text='{"type":"event_msg","payload":',
        )

        self.assertEqual(
            result,
            {"complete": {"total_tokens": 25, "completed_at": 110}},
        )


if __name__ == "__main__":
    unittest.main()
