import unittest

from ccc.sessions import _turn_status


class InterruptionCodeTests(unittest.TestCase):
    def test_camel_case_usage_limit_is_quota(self):
        self.assertEqual(_turn_status({"status": "failed", "error": {"codexErrorInfo": "usageLimitExceeded"}}), "quota")

    def test_snake_case_usage_limit_is_quota(self):
        self.assertEqual(_turn_status({"status": "failed", "error": {"codex_error_info": "usage_limit_exceeded"}}), "quota")

    def test_http_connection_failure_is_network(self):
        self.assertEqual(_turn_status({"status": "failed", "error": {"codexErrorInfo": "http_connection_failed"}}), "network")

    def test_project_spend_limit_is_budget(self):
        self.assertEqual(_turn_status({"status": "failed", "error": {"codexErrorInfo": "project_spend_limit_exceeded"}}), "budget")

    def test_message_text_alone_does_not_mean_quota(self):
        self.assertNotEqual(_turn_status({"status": "failed", "error": {"message": "usageLimitExceeded"}}), "quota")

    def test_interrupted_network_error_is_stopped(self):
        self.assertEqual(_turn_status({"status": "interrupted", "error": {"codexErrorInfo": "http_connection_failed"}}), "stopped")


if __name__ == "__main__":
    unittest.main()
