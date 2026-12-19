import unittest

from ccc.outcome import blocked


class ToolOutcomeBlockedTests(unittest.TestCase):
    PREFIX = (
        "Failed to create unified exec process: "
        "app runtime provisioning service is unavailable"
    )

    def marker(self):
        return {
            "type": "commandExecution",
            "status": "failed",
            "exitCode": -1,
            "aggregatedOutput": self.PREFIX + ": details",
        }

    def success(self):
        return {
            "type": "commandExecution",
            "status": "completed",
            "exitCode": 0,
        }

    def test_recognizes_canonical_and_legacy_marker_shapes(self):
        self.assertIs(blocked([self.marker()]), True)
        self.assertIs(
            blocked([{
                "type": "CommandExecution",
                "status": "failed",
                "exit_code": -1,
                "aggregated_output": self.PREFIX + ": details",
            }]),
            True,
        )

    def test_later_successful_execution_clears_marker(self):
        self.assertIs(blocked([self.marker(), self.success()]), False)

    def test_success_before_marker_does_not_clear_marker(self):
        self.assertIs(blocked([self.success(), self.marker()]), True)

    def test_ordinary_failure_and_missing_output_do_not_clear_marker(self):
        ordinary_failure = {
            "type": "commandExecution",
            "status": "failed",
            "exitCode": 1,
            "aggregatedOutput": "command failed",
        }
        missing_output = {
            "type": "commandExecution",
            "status": "failed",
            "exitCode": -1,
            "aggregatedOutput": "",
        }
        self.assertIs(blocked([self.marker(), ordinary_failure]), True)
        self.assertIs(blocked([self.marker(), missing_output]), True)

    def test_unrelated_failures_and_text_matches_do_not_block(self):
        cases = [
            {
                "type": "commandExecution",
                "status": "failed",
                "exitCode": 2,
                "aggregatedOutput": self.PREFIX,
            },
            {
                "type": "commandExecution",
                "status": "failed",
                "exitCode": -1,
                "aggregatedOutput": "context " + self.PREFIX,
            },
            {
                "type": "message",
                "status": "failed",
                "exitCode": -1,
                "aggregatedOutput": self.PREFIX,
            },
        ]
        for item in cases:
            with self.subTest(item=item):
                self.assertIs(blocked([item]), False)

    def test_invalid_inputs_do_not_block(self):
        for items in (None, {}, "items", [None], ["invalid"], [123]):
            with self.subTest(items=items):
                self.assertIs(blocked(items), False)


if __name__ == "__main__":
    unittest.main()