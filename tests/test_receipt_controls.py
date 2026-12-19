import unittest
from tests import test_pending

class ReceiptControls(unittest.TestCase):
    setUp=test_pending.Pending.setUp
    tearDown=test_pending.Pending.tearDown
    start=test_pending.Pending.start
    add=test_pending.Pending.add

    def setup_record(self):
        job=self.start()
        self.db.change(job,"sending",state="check")
        return job,self.db.pending(self.clock)

    def test_check_now_only_changes_deadline(self):
        job,record=self.setup_record()
        self.assertFalse(self.db.reconcile(record,None,self.clock))
        self.assertEqual(self.db.receipt_status(job)["tries"],1)
        self.assertFalse(self.db.request_receipt(job,"unrelated"))
        self.assertIsNone(self.db.pending(self.clock))
        self.assertTrue(self.db.request_receipt(job,self.nonce))
        self.assertEqual(self.db.pending(self.clock)["nonce"],self.nonce)
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertFalse(self.r.sent)

    def test_unknown_never_requeues_and_exact_receipt_still_matches(self):
        job,record=self.setup_record()
        self.assertFalse(self.db.action(job,"wait",confirmed_nonce=self.nonce))
        self.db.reconcile(record,None,self.clock)
        self.assertFalse(self.db.action(job,"wait"))
        self.assertFalse(self.db.action(job,"wait",confirmed_nonce="wrong"))
        self.assertFalse(self.db.action(job,"wait",confirmed_nonce=self.nonce))
        self.assertIsNotNone(self.db.receipt_status(job))
        self.assertEqual(self.db.jobs()[0]["submission"],"unknown")
        self.assertTrue(self.db.reconcile(record,"new",self.clock))
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertEqual(self.db.jobs()[0]["submission"],"accepted")

    def test_dialog_stale_after_recovery(self):
        job,record=self.setup_record()
        self.assertTrue(self.db.reconcile(record,"new",self.clock))
        self.assertFalse(self.db.action(job,"wait",confirmed_nonce=self.nonce))
        self.assertFalse(self.db.request_receipt(job,self.nonce))
        self.assertEqual(self.db.jobs()[0]["state"],"running")

    def test_unrelated_account_cannot_trigger_lookups(self):
        job,record=self.setup_record()
        self.db.set(account="other")
        self.assertIsNone(self.db.pending(self.clock))
        self.assertFalse(self.db.request_receipt(job,self.nonce))
