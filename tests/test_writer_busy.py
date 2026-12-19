import unittest
from types import SimpleNamespace

from tests import test_engine as base
from ccc.engine import ACTIVE_WRITER_RETRY_DELAYS, ACTIVE_WRITER_RETRY_INTERVAL, Engine
from ccc.rpc import ActiveWriterError
from ccc.store import MAX_ACTIVE_WRITER_RETRIES, Store


class WriterDriver(base.Driver):
    def __init__(self):
        super().__init__()
        self.busy = True
        self.busy_error = ActiveWriterError
        self.fail_after_receipt = False
        self.resume_calls = 0
        self.inspect_calls = 0
        self.quota_reads = 0

    def read(self, rpc, pool):
        self.quota_reads += 1
        return super().read(rpc, pool)

    def inspect_thread(self, rpc, tid):
        self.inspect_calls += 1
        return super().inspect_thread(rpc, tid)

    def resume(self, rpc, tid, turn, prompt, *args):
        self.resume_calls += 1
        if self.busy:
            raise self.busy_error("thread already has an active writer")
        rpc.before_turn()
        if self.fail_after_receipt:
            self.sent.append((tid, prompt))
            raise TimeoutError("submission response was lost")
        return self.send_new(rpc, tid, prompt, *args)


class WriterBusyTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    add = base.Tests.add

    def setUp(self):
        base.Tests.setUp(self)
        self.r = WriterDriver()
        self.e.api = self.e.limits = self.e.sessions = self.r

    def dispatch(self):
        self.e.dispatch(self.db.jobs()[0])
        return self.db.jobs()[0]

    def has_receipt(self, job_id):
        return self.db.db.execute(
            "select 1 from pending_receipts where job=?", (job_id,)
        ).fetchone() is not None

    def enable_owner_queue(self, *, delivery_timeout=False, unavailable=False):
        from ccc.sessions import ResumeQueueUnavailable
        self.r.supports_owner_queue = lambda: True
        self.queue_writes = []
        def enqueue(rpc, tid, prior, prompt, *opts):
            if unavailable:
                raise ResumeQueueUnavailable("queue already contains user input")
            nonce = rpc.before_turn()
            self.queue_writes.append((tid, prior, prompt, nonce))
            if delivery_timeout:
                raise TimeoutError("queue acknowledgement lost")
            return "unique-native-queue-id"
        self.r.enqueue_resume = enqueue

    def test_owner_queue_admission_waits_for_exact_nonce_across_restart(self):
        self.enable_owner_queue()
        job_id = self.add("original", "saved continuation")
        self.assertEqual(self.dispatch()["state"], "check")
        self.assertEqual(self.r.sent, [])
        self.assertEqual(len(self.queue_writes), 1)
        self.assertEqual(self.queue_writes[0][:3], ("original", "old", "saved continuation"))
        nonce = self.queue_writes[0][3]
        self.assertEqual(self.db.pending(self.clock)["native_queue_id"], "unique-native-queue-id")
        self.assertFalse(self.db.action(job_id, "continue"))
        self.e.release()
        self.db.close()
        self.db = Store(self.path)
        self.e = Engine(self.db, self.r, self.r, self.r, lambda: self.clock)
        record = self.db.pending(self.clock)
        self.assertEqual(record["nonce"], nonce)
        self.assertFalse(self.db.reconcile(record, None, self.clock))
        self.assertIn("尚未确认", self.db.jobs()[0]["note"])
        from ccc.receipt import find
        def receipt_rpc(method, params):
            if method == "thread/read":
                return {"thread":{"id":"original"}}
            return {"data":[{"id":"new","items":[{"type":"userMessage","clientId":nonce}]},
                            {"id":"old","items":[]}], "nextCursor":None}
        matching = find(SimpleNamespace(call=receipt_rpc), "original", nonce, "old", strict=True)
        self.assertTrue(self.db.reconcile(record, matching, self.clock+31))
        self.assertEqual(self.db.jobs()[0]["turn_id"], "new")
        self.assertEqual(self.db.jobs()[0]["submission"], "accepted")
        self.assertFalse(self.has_receipt(job_id))
        self.assertEqual(len(self.queue_writes), 1)

    def test_owner_queue_transport_loss_stays_uncertain_no_second_send(self):
        self.enable_owner_queue(delivery_timeout=True)
        job_id = self.add("original")
        job = self.dispatch()
        self.assertEqual((job["state"],job["submission"]), ("check","unknown"))
        self.assertTrue(self.has_receipt(job_id))
        self.assertFalse(self.db.pending(self.clock)["native_queue_id"])
        self.dispatch()
        self.assertEqual(len(self.queue_writes),1)
        self.assertEqual(self.r.sent, [])

    def test_existing_owner_queue_does_not_send_or_reserve(self):
        self.enable_owner_queue(unavailable=True)
        job_id = self.add("original")
        job = self.dispatch()
        self.assertEqual(job["state"], "wait")
        self.assertFalse(self.has_receipt(job_id))
        self.assertEqual(self.queue_writes, [])
        self.assertEqual(self.r.sent, [])

    def test_original_advanced_manually_while_waiting_is_not_ours(self):
        self.enable_owner_queue()
        job_id = self.add("original")
        self.e.owner="owner"
        self.r.inspect_thread=lambda *args: {"thread_id":"original","turn_id":"manual","status":"running"}
        self.r.call=lambda method,params: {"data":[{"id":"manual"},{"id":"old"}],"nextCursor":None}
        self.e.check_external_resumes(self.r,{"account":"a","state":"blocked"})
        job=self.db.jobs()[0]
        self.assertEqual((job["state"],job["turn_id"]),("stop","old"))
        self.assertIn("原会话已由外部接手",job["note"])
        self.assertFalse(self.has_receipt(job_id))
        self.dispatch()
        self.assertEqual(self.queue_writes,[])
        self.assertEqual(self.r.sent,[])

    def test_manual_check_never_claims_a_pending_queue_or_another_thread(self):
        self.enable_owner_queue()
        job_id=self.add("original")
        self.e.owner="owner"
        real_inspect=self.r.inspect_thread
        self.r.inspect_thread=lambda *args: {"thread_id":"other","turn_id":"manual","status":"running"}
        self.e.check_external_resumes(self.r,{"account":"a"})
        self.assertEqual(self.db.jobs()[0]["state"],"wait")
        self.r.inspect_thread=real_inspect
        self.dispatch()
        self.r.inspect_thread=lambda *args: {"thread_id":"original","turn_id":"anything","status":"running"}
        self.e.check_external_resumes(self.r,{"account":"a"})
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertTrue(self.has_receipt(job_id))
        self.assertEqual(len(self.queue_writes),1)

    def test_malformed_manual_probe_isolated_from_other_jobs(self):
        first=self.add("older")
        second=self.add("newer")
        self.e.owner="owner"
        def inspect(_rpc,tid):
            if tid=="older":
                raise RuntimeError("malformed read")
            return {"thread_id":tid,"turn_id":"manual","status":"running"}
        self.r.inspect_thread=inspect
        self.r.call=lambda *args: {"data":[{"id":"manual"},{"id":"old"}]}
        self.e.check_external_resumes(self.r,{"account":"a"})
        rows={row["id"]:row for row in self.db.jobs()}
        self.assertEqual(rows[first]["state"],"wait")
        self.assertEqual(rows[second]["state"],"stop")

    def test_mismatched_or_rewound_latest_is_not_manual_takeover(self):
        self.add("original")
        self.e.owner="owner"
        self.r.inspect_thread=lambda *args: {"thread_id":"original","turn_id":"earlier","status":"completed"}
        self.r.call=lambda *args: {"data":[{"id":"earlier"},{"id":"even_earlier"}]}
        self.e.check_external_resumes(self.r,{"account":"a"})
        self.assertEqual(self.db.jobs()[0]["state"],"wait")

    def fake_queue_review(self,*,ack=True,delete=True,edited=False,replaced=False,changed_owner=False):
        self.enable_owner_queue(delivery_timeout=not ack)
        self.add("original","continuation")
        self.dispatch()
        self.e.owner="fixture-owner"
        record=self.db.pending(self.clock)
        self.r.inspect_thread=lambda *args: {"thread_id":"original","turn_id":"manual","status":"running"}
        calls=[]
        def call(method,params):
            calls.append((method,params))
            if method=="thread/turns/list":
                return {"data":[{"id":"manual"},{"id":"old"}]}
            if method=="account/rateLimits/read":
                return {"accountId":"new-owner" if changed_owner else "fixture-owner"}
            if method=="thread/queue/list":
                return {"data":[{"id":"keep-other-item","clientUserMessageId":"other","input":[]},
                    {"id":"different" if replaced else "unique-native-queue-id",
                    "clientUserMessageId":record["nonce"],"input":[{"type":"text","text":
                    ("edited" if edited and sum(i[0]=="thread/queue/list" for i in calls)>1 else "continuation")}]}]}
            if method=="thread/queue/delete":
                return {"deleted":delete}
            raise AssertionError(method)
        self.r.call=call
        self.e.review_native_queue(self.r,record,self.clock)
        return calls

    def test_manual_takeover_withdraws_only_pending_own_item_after_ack_loss(self):
        calls=self.fake_queue_review(ack=False)
        self.assertEqual([p for method,p in calls if method=="thread/queue/delete"],
                         [{"threadId":"original","queuedSubmissionId":"unique-native-queue-id"}])
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"]),("stop","not_sent"))
        self.assertFalse(self.has_receipt(row["id"]))
        self.assertEqual(len(self.queue_writes),1)

    def test_native_queue_uncertain_withdrawal_still_never_resends(self):
        calls=self.fake_queue_review(delete=False)
        self.assertEqual(sum(m=="thread/queue/delete" for m,_ in calls),1)
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"]),("check","unknown"))
        self.assertTrue(self.has_receipt(row["id"]))
        self.assertIn("撤回", row["note"])

    def test_edit_to_our_queued_message_is_not_deleted(self):
        calls=self.fake_queue_review(edited=True)
        self.assertNotIn("thread/queue/delete",[m for m,_ in calls])
        self.assertEqual(self.db.jobs()[0]["state"],"check")

    def test_changed_account_or_replaced_entry_is_not_deleted(self):
        calls=self.fake_queue_review(changed_owner=True)
        self.assertNotIn("thread/queue/delete",[m for m,_ in calls])
        self.assertEqual(self.db.jobs()[0]["state"],"check")

    def test_busy_waits_without_attempt_or_receipt_then_sends_once(self):
        self.add("original")
        job = self.dispatch()

        self.assertEqual(job["state"], "wait")
        self.assertEqual(job["due"], self.clock + ACTIVE_WRITER_RETRY_DELAYS[0])
        self.assertEqual(job["writer_retries"], 1)
        self.assertEqual(job["attempts"], 0)
        self.assertFalse(self.has_receipt(job["id"]))
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [])
        self.assertIn("额度已恢复", job["note"])
        self.assertIn("原对话仍被 Codex 占用", job["note"])
        self.assertIn("正文未发送", job["note"])

        self.e.step()
        self.assertEqual(self.r.resume_calls, 1)

        self.clock += ACTIVE_WRITER_RETRY_DELAYS[0]
        self.r.busy = False
        self.e.step()
        job = self.db.jobs()[0]
        self.assertEqual(job["state"], "running")
        self.assertEqual(self.r.resume_calls, 2)
        self.assertEqual(len(self.r.sent), 1)
        self.assertFalse(self.has_receipt(job["id"]))

        self.e.dispatch(job)
        self.assertEqual(self.r.resume_calls, 2)
        self.assertEqual(len(self.r.sent), 1)

    def test_restart_waits_until_due_and_rechecks_original_thread(self):
        self.add("original")
        first = self.dispatch()
        self.assertEqual(first["state"], "wait")
        self.assertEqual(first["writer_retries"], 1)

        self.e.release()
        self.db.close()
        self.db = Store(self.path)
        self.e = Engine(self.db, self.r, self.r, self.r, lambda: self.clock)
        self.e.watch = SimpleNamespace(scan=lambda *args: None)

        self.e.step()
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.db.jobs()[0]["state"], "wait")

        self.r.status = "completed"
        self.clock += ACTIVE_WRITER_RETRY_DELAYS[0]
        self.e.step()

        job = self.db.jobs()[0]
        self.assertEqual(job["state"], "stop")
        self.assertEqual(self.r.inspect_calls, 2)
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [])

    def test_busy_retries_persist_after_restart_until_release_and_send_once(self):
        self.add("original", "original")
        delays = (*ACTIVE_WRITER_RETRY_DELAYS,
                  ACTIVE_WRITER_RETRY_INTERVAL, ACTIVE_WRITER_RETRY_INTERVAL)

        for count, delay in enumerate(delays, start=1):
            if count > 1:
                self.clock += delays[count - 2]
            job = self.dispatch()
            self.assertEqual(job["state"], "wait")
            self.assertEqual(job["writer_retries"], count)
            self.assertEqual(job["due"], self.clock + delay)
            self.assertEqual(job["attempts"], 0)
            self.assertFalse(self.has_receipt(job["id"]))
            self.assertEqual(self.r.sent, [])

        self.assertIn("自动复核并重试", job["note"])
        self.assertIn("可随时暂停或取消", job["note"])
        self.assertEqual(self.r.inspect_calls, len(delays))
        self.assertEqual(self.r.quota_reads, len(delays))

        self.e.release()
        self.db.close()
        self.db = Store(self.path)
        self.e = Engine(self.db, self.r, self.r, self.r, lambda: self.clock)
        self.e.watch = SimpleNamespace(scan=lambda *args: None)

        self.e.step()
        job = self.db.jobs()[0]
        self.assertEqual(job["state"], "wait")
        self.assertEqual(job["writer_retries"], len(delays))
        self.assertEqual(self.r.resume_calls, len(delays))

        self.clock += ACTIVE_WRITER_RETRY_INTERVAL
        self.r.busy = False
        self.e.step()
        job = self.db.jobs()[0]
        self.assertEqual(job["state"], "running")
        self.assertEqual(job["thread_id"], "original")
        self.assertEqual(job["turn_id"], "t2")
        self.assertEqual(self.r.resume_calls, len(delays) + 1)
        self.assertEqual(self.r.sent, [("original", "original")])
        self.assertFalse(self.has_receipt(job["id"]))

        self.e.dispatch(job)
        self.assertEqual(self.r.resume_calls, len(delays) + 1)
        self.assertEqual(self.r.sent, [("original", "original")])

    def test_writer_retry_count_is_capped_without_stopping_retries(self):
        self.add("original")
        job = self.dispatch()
        with self.db.lock, self.db.db:
            self.db.db.execute(
                "update jobs set writer_retries=?,due=? where id=?",
                (MAX_ACTIVE_WRITER_RETRIES - 1, self.clock, job["id"]),
            )

        for _ in range(2):
            job = self.db.jobs()[0]
            self.e.dispatch(job)
            job = self.db.jobs()[0]
            self.assertEqual(job["state"], "wait")
            self.assertEqual(job["writer_retries"], MAX_ACTIVE_WRITER_RETRIES)
            self.assertEqual(job["due"], self.clock + ACTIVE_WRITER_RETRY_INTERVAL)
            self.clock += ACTIVE_WRITER_RETRY_INTERVAL

        self.assertEqual(self.r.resume_calls, 3)
        self.assertEqual(self.r.sent, [])
        self.assertFalse(self.has_receipt(job["id"]))

    def test_manual_continue_revalidates_original_thread(self):
        self.add("original")
        waiting = self.dispatch()
        self.assertTrue(self.db.action(waiting["id"], "pause"))
        self.assertTrue(self.db.action(waiting["id"], "wait"))
        continued = self.db.jobs()[0]
        self.assertEqual(continued["writer_retries"], 0)

        self.clock += ACTIVE_WRITER_RETRY_DELAYS[0]
        self.r.status = "completed"
        self.e.dispatch(self.db.jobs()[0])
        stopped = self.db.jobs()[0]
        self.assertEqual(stopped["state"], "stop")
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [])

    def test_cancelled_busy_wait_is_never_retried(self):
        self.add("original")
        waiting = self.dispatch()
        self.assertTrue(self.db.action(waiting["id"], "cancel"))
        self.clock += ACTIVE_WRITER_RETRY_DELAYS[0]
        self.e.step()
        cancelled = self.db.jobs()[0]
        self.assertEqual(cancelled["state"], "cancel")
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [])

    def test_busy_wait_does_not_block_other_ready_jobs(self):
        self.add("original")
        waiting = self.dispatch()
        self.add()

        self.e.schedule(self.r)

        jobs = self.db.jobs()
        original = next(job for job in jobs if job["thread_id"] == "original")
        self.assertEqual(original["state"], "wait")
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [("new", "do")])

    def test_untyped_active_writer_text_does_not_enter_retry_loop(self):
        self.add("original")
        self.r.busy_error = RuntimeError

        job = self.dispatch()

        self.assertEqual(job["state"], "check")
        self.assertEqual(job["writer_retries"], 0)
        self.assertEqual(job["attempts"], 0)
        self.assertFalse(self.has_receipt(job["id"]))
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(self.r.sent, [])

    def test_exception_after_receipt_is_uncertain_and_never_retried(self):
        self.add("original")
        self.r.busy = False
        self.r.fail_after_receipt = True

        job = self.dispatch()
        self.assertEqual(job["state"], "check")
        self.assertEqual(job["attempts"], 0)
        self.assertEqual(job["writer_retries"], 0)
        self.assertTrue(self.has_receipt(job["id"]))
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(len(self.r.sent), 1)

        self.dispatch()
        self.assertEqual(self.r.resume_calls, 1)
        self.assertEqual(len(self.r.sent), 1)


if __name__ == "__main__":
    unittest.main()