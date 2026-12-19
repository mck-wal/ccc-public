import unittest
from unittest.mock import patch

from tests import test_engine as base


class MonitorRetry(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def test_temporary_inspection_disconnect_recovers_without_resending(self):
        self.add()
        self.e.step()
        self.assertEqual(len(self.r.sent), 1)

        self.clock += 16
        with patch.object(
            self.r,
            "inspect_thread",
            side_effect=[
                ConnectionError("temporary disconnect"),
                {"turn_id": "t2", "status": "completed"},
            ],
        ) as inspect_thread:
            self.e.step()
            self.assertEqual(self.db.jobs()[0]["state"], "running")

            self.clock += 6
            self.e.step()

        self.assertEqual(self.db.jobs()[0]["state"], "done")
        self.assertEqual(inspect_thread.call_count, 2)
        self.assertEqual(len(self.r.sent), 1)

    def test_repeated_inspection_disconnects_never_resend_or_complete(self):
        self.add()
        self.e.step()
        self.assertEqual(len(self.r.sent), 1)

        with patch.object(
            self.r,
            "inspect_thread",
            side_effect=ConnectionError("persistent disconnect"),
        ) as inspect_thread:
            self.clock += 16
            self.e.step()
            self.clock += 6
            self.e.step()
            self.clock += 16
            self.e.step()
            self.clock += 31
            self.e.step()

        self.assertEqual(inspect_thread.call_count, 4)
        self.assertEqual(self.db.jobs()[0]["state"], "running")
        self.assertEqual(len(self.r.sent), 1)
