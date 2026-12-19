import json
import tempfile
import unittest
from pathlib import Path

from ccc.turn_usage import history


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


def _completed(turn_id, completed_at, error=None):
    payload = {
        "type": "task_complete",
        "turn_id": turn_id,
        "completed_at": completed_at,
    }
    if error is not None:
        payload["error"] = error
    return _event(payload)


class HistoryLineTests(unittest.TestCase):
    def write_events(self, path, events, trailing_text=None):
        with path.open("w", encoding="utf-8") as stream:
            for event in events:
                stream.write(json.dumps(event) + "\n")
            if trailing_text is not None:
                stream.write(trailing_text)

    def test_error_turn_is_skipped_and_remains_the_next_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            self.write_events(
                path,
                [
                    _token_count(100),
                    _started("failed"),
                    _token_count(130),
                    _completed("failed", BASE + 10, error="request failed"),
                    _started("successful"),
                    _token_count(160),
                    _completed("successful", BASE + 20),
                ],
            )

            result = history(path, BASE)

        self.assertEqual(set(result), {"successful"})
        self.assertEqual(result["successful"]["total_tokens"], 30)
        self.assertEqual(result["successful"]["completed_at"], BASE + 20)

    def test_incomplete_trailing_line_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            self.write_events(
                path,
                [
                    _token_count(100),
                    _started("complete"),
                    _token_count(140),
                    _completed("complete", BASE + 10),
                ],
                trailing_text='{"type":"event_msg","payload":',
            )

            result = history(path, BASE)

        self.assertEqual(set(result), {"complete"})
        self.assertEqual(result["complete"]["total_tokens"], 40)

    def test_repeated_reads_and_since_filter_are_consistent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            self.write_events(
                path,
                [
                    _token_count(100),
                    _started("early"),
                    _token_count(120),
                    _completed("early", BASE + 10),
                    _started("late"),
                    _token_count(150),
                    _completed("late", BASE + 20),
                ],
            )

            all_rows = history(path, BASE)
            repeated_rows = history(path, BASE)
            filtered_rows = history(path, BASE + 15)

        self.assertEqual(repeated_rows, all_rows)
        self.assertEqual(set(all_rows), {"early", "late"})
        self.assertEqual(set(filtered_rows), {"late"})
        self.assertEqual(filtered_rows["late"], all_rows["late"])


if __name__ == "__main__":
    unittest.main()
