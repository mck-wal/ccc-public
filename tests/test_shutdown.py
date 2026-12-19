import unittest

from tests import test_engine as base


class ShutdownTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def _set_status(self, job_id, status):
        self.assertTrue(self.db.change(job_id,"wait",state=status))

    @staticmethod
    def _is_set(flag):
        return flag.is_set() if hasattr(flag, "is_set") else bool(flag)

    def test_sending_job_blocks_shutdown(self):
        self._set_status(self.add(), "sending")

        self.assertFalse(self.e.request_shutdown())
        self.assertFalse(self._is_set(self.e.stop))
        self.assertFalse(self._is_set(self.e.woken))

    def test_running_job_blocks_shutdown(self):
        self._set_status(self.add(), "running")

        self.assertFalse(self.e.request_shutdown())
        self.assertFalse(self._is_set(self.e.stop))
        self.assertFalse(self._is_set(self.e.woken))

    def test_idle_engine_allows_idempotent_shutdown(self):
        self.assertTrue(self.e.request_shutdown())
        self.assertTrue(self._is_set(self.e.stop))
        self.assertTrue(self._is_set(self.e.woken))

        self.assertTrue(self.e.request_shutdown())
        self.assertTrue(self._is_set(self.e.stop))
        self.assertTrue(self._is_set(self.e.woken))

    def test_waiting_job_allows_idempotent_shutdown(self):
        self.add()  # New jobs default to wait.

        self.assertTrue(self.e.request_shutdown())
        self.r.state="idle"
        self.e.step()
        self.e.schedule(self.r)
        self.assertFalse(self.r.sent or self.r.anchors)
        self.assertTrue(self._is_set(self.e.stop))
        self.assertTrue(self._is_set(self.e.woken))

        self.assertTrue(self.e.request_shutdown())
        self.assertTrue(self._is_set(self.e.stop))
        self.assertTrue(self._is_set(self.e.woken))
