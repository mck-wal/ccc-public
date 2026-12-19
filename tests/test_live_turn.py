import json
import tempfile
import unittest
from pathlib import Path

from ccc.outcome import unfinished


class UnfinishedTurnTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.jsonl_path = Path(self.temp_dir.name) / "events.jsonl"

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def event(event_type, turn_id):
        return {
            "type": "event_msg",
            "payload": {"type": event_type, "turn_id": turn_id},
        }

    def write_events(self, *events):
        lines = [json.dumps(event) for event in events]
        self.jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.jsonl_path

    def test_matching_task_started_is_unfinished(self):
        path = self.write_events(self.event("task_started", "a"))

        self.assertTrue(unfinished(path, "a"))

    def test_task_complete_ends_the_matching_turn(self):
        path = self.write_events(
            self.event("task_started", "a"),
            self.event("task_complete", "a"),
        )

        self.assertFalse(unfinished(path, "a"))

    def test_turn_aborted_ends_the_matching_turn(self):
        path = self.write_events(
            self.event("task_started", "a"),
            self.event("turn_aborted", "a"),
        )

        self.assertFalse(unfinished(path, "a"))

    def test_start_for_another_turn_is_not_unfinished(self):
        path = self.write_events(self.event("task_started", "b"))

        self.assertFalse(unfinished(path, "a"))

    def test_later_start_for_another_turn_supersedes_the_requested_turn(self):
        path = self.write_events(
            self.event("task_started", "a"),
            self.event("task_started", "b"),
        )

        self.assertFalse(unfinished(path, "a"))

    def test_item_completed_can_indicate_same_turn_activity(self):
        path = self.write_events(self.event("item_completed", "a"))

        self.assertTrue(unfinished(path, "a"))

    def test_item_completed_does_not_reopen_a_completed_turn(self):
        path = self.write_events(
            self.event("task_started", "a"),
            self.event("task_complete", "a"),
            self.event("item_completed", "a"),
        )

        self.assertFalse(unfinished(path, "a"))

    def test_unknown_event_at_the_tail_fails_closed(self):
        path = self.write_events(
            self.event("task_started", "a"),
            self.event("future_event_type", "a"),
        )

        self.assertFalse(unfinished(path, "a"))

    def test_empty_tail_line_fails_closed(self):
        started = json.dumps(self.event("task_started", "a"))
        self.jsonl_path.write_text(started + "\n\n", encoding="utf-8")

        self.assertFalse(unfinished(self.jsonl_path, "a"))

    def test_malformed_tail_line_fails_closed(self):
        started = json.dumps(self.event("task_started", "a"))
        self.jsonl_path.write_text(started + "\n{broken json}\n", encoding="utf-8")

        self.assertFalse(unfinished(self.jsonl_path, "a"))

    def test_empty_file_is_not_unfinished(self):
        self.jsonl_path.write_text("", encoding="utf-8")

        self.assertFalse(unfinished(self.jsonl_path, "a"))

    def test_user_message_text_does_not_define_turn_boundaries(self):
        user_message = {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": "task_started task_complete turn_aborted turn_id=a",
                    }
                ],
            },
        }

        path = self.write_events(user_message)
        self.assertFalse(unfinished(path, "a"))

        path = self.write_events(self.event("task_started", "a"), user_message)
        self.assertTrue(unfinished(path, "a"))


if __name__ == "__main__":
    unittest.main()
