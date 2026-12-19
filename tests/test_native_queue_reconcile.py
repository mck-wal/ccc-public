"""Native queue receipts, including an external turn between admission and delivery."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ccc.receipt import NativeQueueMatch, Unavailable, find, find_native_queue
from ccc.store import Store


def timeline(*pages, thread="original"):
    responses=iter({"data": turns, "nextCursor": cursor} for turns,cursor in pages)
    def call(method,params):
        if method=="thread/read":
            return {"thread":{"id":thread}}
        assert method=="thread/turns/list"
        return next(responses)
    return SimpleNamespace(call=call)


def turn(identifier,*nonces):
    return {"id":identifier,"items":[{"type":"userMessage","clientId":nonce} for nonce in nonces]}


class NativeQueueTimeline(unittest.TestCase):
    def test_intervening_turn_confirms_delivery_only_for_native_queue(self):
        source=[turn("late-manual","l"),turn("queue","my-nonce"),
                turn("early-manual","m"),turn("old","old-message")]
        self.assertIsNone(find(timeline((source,None)),"original","my-nonce","old",strict=True))
        self.assertEqual(find_native_queue(timeline((source,None)),"original","my-nonce","old",strict=True),
                         NativeQueueMatch("queue",True))

    def test_later_manual_turn_is_not_interleaved(self):
        source=[turn("late-manual","l"),turn("queue","my-nonce"),turn("old","old-message")]
        self.assertEqual(find_native_queue(timeline((source,None)),"original","my-nonce","old",strict=True),
                         NativeQueueMatch("queue",False))

    def test_original_anchor_must_be_reached_on_authoritative_page(self):
        first=[turn("queue","my-nonce"),turn("middle","human")]
        next_page=timeline((first,"page-two"),([turn("old")],None))
        self.assertEqual(find_native_queue(next_page,"original","my-nonce","old",strict=True),
                         NativeQueueMatch("queue",True))
        for old in (timeline((first,None)),timeline((first,"reused"),([turn("older")],"reused"))):
            with self.subTest(old=old),self.assertRaises(Unavailable):
                find_native_queue(old,"original","my-nonce","old",strict=True)

    def test_matching_nonce_before_original_does_not_count(self):
        source=[turn("old","old-message"),turn("earlier","my-nonce")]
        self.assertIsNone(find_native_queue(timeline((source,None)),"original","my-nonce","old",strict=True))

    def test_duplicate_nonce_is_not_an_authoritative_receipt(self):
        for bad in ([turn("duplicate","my-nonce","human"),turn("old")],
                    [turn("dup-1","my-nonce"),turn("dup-2","my-nonce"),turn("old")]):
            with self.subTest(bad=bad),self.assertRaises(Unavailable):
                find_native_queue(timeline((bad,None)),"original","my-nonce","old",strict=True)

    def test_wrong_thread_or_missing_original_is_rejected(self):
        with self.assertRaises(Unavailable):
            find_native_queue(timeline(([],None),thread="different"),"original","my-nonce","old",strict=True)
        self.assertIsNone(find_native_queue(timeline(([],None)),"original","my-nonce","",strict=True))


class NativeQueueStore(unittest.TestCase):
    clock=1_800_000_000

    def setUp(self):
        self.temp=TemporaryDirectory()
        self.path=Path(self.temp.name)/"ccc.sqlite"
        self.db=Store(self.path)
        self.db.set(account="a",notifications=True)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.db.close()
        self.temp.cleanup()

    def recreate(self):
        self.db.close()
        self.db=Store(self.path)

    def reserve(self,*,native=True,thread="original",old="old"):
        jid=self.db.add(thread,"continue",self.temp.name,"gpt-6-luna","low",
                        account="a",thread_id=thread,turn_id=old)
        self.assertTrue(self.db.change(jid,"wait",state="sending"))
        nonce=self.db.prepare_receipt(jid,thread,old,"continue",native_queue=native)
        return jid,nonce

    def test_intent_survives_crash_before_queue_ack_and_interleaved_is_not_success(self):
        jid,nonce=self.reserve()
        self.recreate()
        record=self.db.pending(self.clock)
        self.assertEqual((record["nonce"],record["native_queue_intent"],record["native_queue_id"]),(nonce,1,""))
        self.assertFalse(self.db.action(jid,"wait"))
        self.assertTrue(self.db.reconcile(record,"after-manual",self.clock,interleaved=True))
        self.assertIsNone(self.db.pending(self.clock))
        job=self.db.jobs()[0]
        self.assertEqual((job["state"],job["submission"],job["turn_id"]),("stop","accepted","after-manual"))
        self.assertIn("不计作自动续作成功",job["note"])
        self.assertEqual(self.db.recoveries(0),{"外部先接手，队列后启动":1})
        self.assertEqual(len(self.db.alerts),1)
        self.assertFalse(self.db.reconcile(record,"after-manual",self.clock,interleaved=True))

    def test_direct_reservation_cannot_be_treated_as_native(self):
        jid,_=self.reserve(native=False)
        self.assertFalse(self.db.confirm_native_resume_queue(jid,"original","old","queue"))
        self.assertTrue(self.db.change(jid,"sending",state="check"))
        record=self.db.pending(self.clock)
        self.assertEqual(record["native_queue_intent"],0)
        self.assertFalse(self.db.reconcile(record,"new",self.clock,interleaved=True))
        self.assertFalse(self.db.retire_withdrawn_native_queue(record,self.clock))
        self.assertFalse(self.db.record_native_queue_observation(record,"queued",self.clock))
        self.assertTrue(self.db.reconcile(record,"new",self.clock))
        self.assertEqual(self.db.jobs()[0]["state"],"running")

    def test_presence_or_absence_never_releases_pending(self):
        jid,nonce=self.reserve()
        self.assertTrue(self.db.confirm_native_resume_queue(jid,"original","old","queue"))
        record=self.db.pending(self.clock)
        self.assertTrue(self.db.record_native_queue_observation(record,"queued",self.clock))
        self.assertIn("仍存有这条",self.db.jobs()[0]["note"])
        self.assertFalse(self.db.record_native_queue_observation(dict(record,nonce="stale"),"absent",self.clock))
        self.assertTrue(self.db.record_native_queue_observation(record,"absent",self.clock))
        self.assertIn("尚不能确认",self.db.jobs()[0]["note"])
        self.assertEqual(self.db.jobs()[0]["submission"],"unknown")
        self.assertFalse(self.db.action(jid,"cancel"))
        self.assertFalse(self.db.action(jid,"wait"))
        self.recreate()
        pending=self.db.pending(self.clock+121)
        self.assertEqual((pending["nonce"],pending["native_queue_id"]),(nonce,"queue"))
        self.assertEqual(self.db.recoveries(0),{"已交给原会话队列":1})

    def test_confirmed_exact_deletion_retires_without_recording_a_turn(self):
        jid,_=self.reserve()
        self.assertTrue(self.db.confirm_native_resume_queue(jid,"original","old","queue"))
        record=self.db.pending(self.clock)
        self.assertFalse(self.db.retire_withdrawn_native_queue(dict(record,thread="different"),self.clock))
        self.assertTrue(self.db.retire_withdrawn_native_queue(record,self.clock))
        self.assertFalse(self.db.retire_withdrawn_native_queue(record,self.clock))
        job=self.db.jobs()[0]
        self.assertEqual((job["state"],job["submission"],job["turn_id"],job["sent"]),("stop","not_sent","old",""))
        self.assertIsNone(self.db.pending(self.clock))
        self.assertEqual(self.db.recoveries(0),{"已撤回原生队列":1})
        self.assertEqual(len(self.db.alerts),1)

    def test_previous_version_queue_ack_migrates_to_native_intent(self):
        jid,nonce=self.reserve()
        self.assertTrue(self.db.confirm_native_resume_queue(jid,"original","old","queue"))
        with self.db.db:
            self.db.db.execute("alter table pending_receipts drop column native_queue_intent")
        self.recreate()
        record=self.db.pending(self.clock)
        self.assertEqual((record["nonce"],record["native_queue_intent"],record["native_queue_id"]),(nonce,1,"queue"))

    def test_nonce_observation_is_account_scoped(self):
        jid,_=self.reserve()
        self.assertTrue(self.db.confirm_native_resume_queue(jid,"original","old","queue"))
        record=self.db.pending(self.clock)
        self.db.set(account="different")
        self.assertFalse(self.db.record_native_queue_observation(record,"queued",self.clock))
        self.assertFalse(self.db.retire_withdrawn_native_queue(record,self.clock))
        self.assertFalse(self.db.reconcile(record,"new",self.clock,interleaved=True))


if __name__=="__main__":
    unittest.main()
