import unittest
from tests import test_pending as base

class ReceiptOutage(unittest.TestCase):
    setUp=base.Pending.setUp
    tearDown=base.Pending.tearDown
    add=base.Pending.add
    start=base.Pending.start

    def test_offline_read_does_not_unlock_manual_requeue(self):
        jid=self.start()
        self.db.change(jid,"sending",state="check")
        self.e.owner="owner"
        calls=[]
        def offline(method,*_):
            calls.append(method)
            if method=="account/rateLimits/read":
                return {"accountId":"owner"}
            raise ConnectionError("private")
        self.r.call=offline
        self.assertFalse(self.e.recover_receipt(self.clock))
        status=self.db.receipt_status(jid)
        self.assertEqual(status["tries"],0)
        self.assertEqual(status["retry_at"],self.clock+60)
        self.assertFalse(self.db.action(jid,"wait",confirmed_nonce=self.nonce))
        self.assertNotIn("turn/start",calls)
        self.assertNotIn("private",repr(self.db.timeline(jid)))

    def test_stale_result_does_not_change_cancelled_job(self):
        jid=self.start()
        self.db.change(jid,"sending",state="check")
        record=self.db.pending(self.clock)
        before=self.db.db.execute(
            "select nonce,tries,retry_at from pending_receipts where job=?",(jid,)
        ).fetchone()

        # Pending receipts indicate a possibly submitted request; cancellation is refused.
        self.assertFalse(self.db.action(jid,"cancel"))
        after_refusal=self.db.db.execute(
            "select nonce,tries,retry_at from pending_receipts where job=?",(jid,)
        ).fetchone()
        self.assertEqual(tuple(after_refusal),tuple(before))

        # Simulate a stale callback racing with an already-cancelled task.
        # Direct state setup is fixture-only; production cancellation remains protected.
        self.db.db.execute("update jobs set state='cancel' where id=?",(jid,))
        self.assertFalse(self.db.reconcile(record,"new-turn",self.clock))
        self.assertEqual(self.db.jobs()[0]["state"],"cancel")
        after_stale=self.db.db.execute(
            "select nonce,tries,retry_at from pending_receipts where job=?",(jid,)
        ).fetchone()
        self.assertEqual(tuple(after_stale),tuple(before))