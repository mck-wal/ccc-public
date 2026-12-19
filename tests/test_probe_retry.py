import unittest
from ccc.engine import probe_delay
from ccc.rpc import RpcError


class ProbeDelayTests(unittest.TestCase):
    probe_delay = staticmethod(probe_delay)

    def test_first_retry_is_five_seconds_for_transient_errors(self):
        exceptions = (
            RuntimeError("quota is not confirmed"),
            OSError("connection failed"),
            TimeoutError("request timed out"),
            RpcError("RPC failed"),
        )

        for exc in exceptions:
            with self.subTest(exception=type(exc).__name__):
                self.assertEqual(self.probe_delay(1, exc), 5)

    def test_first_retry_remains_thirty_seconds_for_permission_and_value_errors(self):
        exceptions = (
            PermissionError("permission denied"),
            ValueError("invalid value"),
        )

        for exc in exceptions:
            with self.subTest(exception=type(exc).__name__):
                self.assertEqual(self.probe_delay(1, exc), 30)

    def test_second_retry_is_sixty_seconds_for_every_error_type(self):
        exceptions = (
            RuntimeError("quota is not confirmed"),
            OSError("connection failed"),
            TimeoutError("request timed out"),
            RpcError("RPC failed"),
            PermissionError("permission denied"),
            ValueError("invalid value"),
        )

        for exc in exceptions:
            with self.subTest(exception=type(exc).__name__):
                self.assertEqual(self.probe_delay(2, exc), 60)

    def test_later_retries_double_and_cap_at_six_hundred_seconds(self):
        expected_delays = {
            3: 120,
            4: 240,
            5: 480,
            6: 600,
            7: 600,
        }
        exceptions = (
            RuntimeError("quota is not confirmed"),
            OSError("connection failed"),
            TimeoutError("request timed out"),
            RpcError("RPC failed"),
            PermissionError("permission denied"),
            ValueError("invalid value"),
        )

        for exc in exceptions:
            for attempt, expected in expected_delays.items():
                with self.subTest(exception=type(exc).__name__, attempt=attempt):
                    self.assertEqual(self.probe_delay(attempt, exc), expected)

    def test_extremely_large_attempt_is_safe_and_capped(self):
        for exc in (RuntimeError("quota is not confirmed"), ValueError("invalid value")):
            with self.subTest(exception=type(exc).__name__):
                self.assertEqual(self.probe_delay(10**9, exc), 600)


if __name__ == "__main__":
    unittest.main()
