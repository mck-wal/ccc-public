"""A true pre-admission restart may retry; an ambiguous one must not."""
import unittest

from ccc.store import Store
from tests import test_recovery_pipeline as fixture


class ResumeRestartBeforeSend(unittest.TestCase):
    setUp=fixture.Pipeline.setUp
    tearDown=fixture.Pipeline.tearDown
    launch=fixture.Pipeline.launch

    def strand(self, setup=None):
        self.e.step()
        self.e.step()
        row=self.db.jobs()[0]
        jid=row["id"]
        self.assertTrue(self.db.change(jid,"wait",state="sending"))
        if setup:
            setup(row)
        self.e.release()
        self.db.close()
        self.db=Store(self.path)
        self.clock=row["due"]+1
        self.r.state="active"
        self.launch()
        return jid

    def test_restart_before_admission_retries_original_once(self):
        jid=self.strand()
        self.assertEqual((self.db.jobs()[0]["state"],self.db.jobs()[0]["submission"]),
                         ("wait","not_sent"))
        self.assertFalse(self.r.sent)
        self.e.step()
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual((row["id"],row["state"],row["submission"]),(jid,"running","accepted"))
        self.assertEqual([p["threadId"] for p in self.r.sent],[fixture.fixtures.THREAD_ID])

    def test_restart_before_admission_respects_newer_manual_turn(self):
        self.strand()
        self.r.latest=fixture.fixtures.turn("manual","completed")
        self.e.step()
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]["state"],"stop")

    def test_restart_after_admission_keeps_unknown_nonce_and_never_resends(self):
        nonces=[]
        def reserve(row):
            nonces.append(self.db.prepare_receipt(row["id"],row["thread_id"],row["turn_id"],"preset"))
        jid=self.strand(reserve)
        self.assertEqual(self.db.receipt_status(jid)["nonce"],nonces[0])
        self.assertFalse(self.db.action(jid,"wait",confirmed_nonce=nonces[0]))
        self.e.step()
        self.assertEqual((self.db.jobs()[0]["state"],self.db.jobs()[0]["submission"]),
                         ("check","unknown"))
        self.assertFalse(self.r.sent)

    def test_legacy_unknown_stays_for_manual_check(self):
        def mark_legacy(row):
            with self.db.db:
                self.db.db.execute("update jobs set submission='legacy' where id=?",(row["id"],))
        jid=self.strand(mark_legacy)
        self.assertFalse(self.db.action(jid,"wait"))
        self.assertEqual((self.db.jobs()[0]["state"],self.db.jobs()[0]["submission"]),
                         ("check","legacy"))
        self.assertFalse(self.r.sent)

    def test_stale_source_key_is_not_requeued(self):
        def change_source(row):
            with self.db.db:
                self.db.db.execute("update jobs set source=? where id=?",("wrong-key",row["id"]))
        self.strand(change_source)
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertFalse(self.r.sent)


if __name__=="__main__":
    unittest.main()
