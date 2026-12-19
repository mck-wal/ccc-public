"""A separate app-server can see a live Desktop-owned turn as interrupted."""
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

from ccc.detect import Watch
from tests import test_engine as base

LEGACY_CONFLICT = "本机记录与会话状态不一致，请核对原会话"


class DesktopTracking(unittest.TestCase):
    def setUp(self):
        base.Tests.setUp(self)
        self.path = Path(self.tmp.name) / "turn.jsonl"
        self.e.owner = "owner"
        self.e.watch = Watch(Path(self.tmp.name))
        self.e.watch.rollout = lambda tid, owner: self.path
        self.q = dict(account="a", pool="codex", state="active")
        self.job = base.Tests.add(self, "thread")
        self.assertTrue(self.db.change(self.job, "wait", state="sending"))
        self.db.prepare_receipt(self.job, "thread", "old", "continue", native_queue=True)
        self.assertTrue(self.db.confirm_native_resume_queue(self.job, "thread", "old", "queue"))
        self.assertTrue(self.db.reconcile(self.db.pending(self.clock), "live", self.clock))
        self.r.inspect_thread = lambda rpc,tid: dict(thread_id=tid,turn_id="live",status="stopped")

    tearDown = base.Tests.tearDown

    def write(self, *records, age=12000):
        lines=[]
        for kind,turn,offset in records:
            stamp = datetime.fromtimestamp(self.clock+offset,timezone.utc).isoformat().replace("+00:00","Z")
            lines.append(json.dumps(dict(timestamp=stamp,type="event_msg",
                payload=dict(type=kind,turn_id=turn,thread_id="thread"))))
        self.path.write_text("\n".join(lines)+"\n",encoding="utf-8")
        os.utime(self.path,(self.clock-age,)*2)

    def row(self):
        return next(j for j in self.db.jobs() if j["id"]==self.job)

    def mark_legacy(self):
        self.assertTrue(self.db.change(self.job,"running",state="check",note=LEGACY_CONFLICT))

    def test_recent_exact_turn_beats_stale_windows_file_time(self):
        self.write(("task_started","live",-85), ("item_completed","live",-2),("token_count",None,0))
        self.e.monitor(self.row())
        self.assertEqual(self.row()["state"],"running")
        self.assertEqual(self.row()["submission"],"accepted")
        self.assertFalse(self.r.sent)

    def test_quiet_turn_enters_read_only_review_then_recovers(self):
        self.write(("task_started","live",-600))
        self.e.monitor(self.row())
        self.assertEqual(self.row()["state"],"check")
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")
        self.write(("task_started","live",-600),("item_completed","live",-1))
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"running")
        self.assertFalse(self.r.sent)

    def test_old_unrelated_or_future_evidence_cannot_reopen(self):
        self.mark_legacy()
        for records in [
            [("task_started","other",0)],
            [("task_started","live",-5000),("item_completed","other",0)],
            [("task_started","live",-5000),("token_count",None,0)],
            [("task_started","live",7200)],
        ]:
            self.write(*records,age=1)
            self.e.review_tracking(self.r,self.q)
            self.assertEqual(self.row()["state"],"check",records)
        self.assertFalse(self.r.sent)

    def test_confirmed_abort_remains_stopped(self):
        self.write(("task_started","live",-5),("turn_aborted","live",-1))
        self.e.monitor(self.row())
        self.assertEqual(self.row()["state"],"stop")
        self.assertFalse(self.r.sent)

    def test_event_time_missing_uses_scoped_payload_time(self):
        event=dict(type="event_msg",payload=dict(type="item_completed",thread_id="thread",
                   turn_id="live",completed_at_ms=(self.clock-6)*1000))
        self.path.write_text(json.dumps(event)+"\n",encoding="utf-8")
        os.utime(self.path,(self.clock-8000,)*2)
        self.assertIs(self.e.turn_still_open(self.row()),True)
        event["payload"]["thread_id"]="foreign"
        self.path.write_text(json.dumps(event)+"\n",encoding="utf-8")
        self.assertIsNone(self.e.turn_still_open(self.row()))

    def test_legacy_timestampless_record_keeps_file_fallback(self):
        event=dict(type="event_msg",payload=dict(type="task_started",turn_id="live"))
        self.path.write_text(json.dumps(event)+"\n",encoding="utf-8")
        os.utime(self.path,(self.clock-15,)*2)
        self.assertIs(self.e.turn_still_open(self.row()),True)
        os.utime(self.path,(self.clock-315,)*2)
        self.assertIsNone(self.e.turn_still_open(self.row()))

    def test_legacy_conflict_returns_to_monitor_only_once(self):
        self.mark_legacy()
        self.write(("task_started","live",-4))
        for _ in range(2):
            self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"running")
        self.assertEqual(self.db.recoveries(0),{"已启动":1})
        self.r.inspect_thread=lambda rpc,tid:dict(thread_id=tid,turn_id="live",status="completed")
        self.e.monitor(self.row())
        self.assertEqual(self.row()["state"],"done")
        self.assertEqual(self.db.recoveries(0),{"轮次结束":1})
        self.assertFalse(self.db.receipt_status(self.job))
        self.assertFalse(self.r.sent)

    def test_stale_legacy_receipt_already_completed(self):
        self.mark_legacy()
        self.r.inspect_thread=lambda rpc,tid:dict(thread_id=tid,turn_id="live",status="completed")
        self.e.review_tracking(self.r,self.q)
        if self.row()["state"]=="running":
            self.e.monitor(self.row())
        self.assertEqual(self.row()["state"],"done")
        self.assertFalse(self.r.sent)

    def test_other_account_new_turn_and_manual_checks_are_untouched(self):
        self.mark_legacy()
        self.write(("task_started","live",-4))
        self.e.review_tracking(self.r,dict(self.q,account="different"))
        self.assertEqual(self.row()["state"],"check")
        self.r.inspect_thread=lambda rpc,tid:dict(thread_id=tid,turn_id="another",status="completed")
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")
        self.db.change(self.job,"check",note="人工核对其他问题")
        self.r.inspect_thread=lambda rpc,tid:dict(thread_id=tid,turn_id="live",status="running")
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")
        self.assertFalse(self.r.sent)

    def test_guard_rechecks_status_and_owner_after_slow_read(self):
        self.mark_legacy()
        def change(rpc,tid):
            self.db.set(account="different")
            return dict(thread_id=tid,turn_id="live",status="running")
        self.r.inspect_thread=change
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")
        self.assertFalse(self.r.sent)

    def test_review_honors_pause_and_shutdown(self):
        self.mark_legacy()
        self.write(("task_started","live",-4))
        self.db.set(paused=True)
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")
        self.db.set(paused=False)
        self.e.review_tracking(self.r,dict(self.q,pool="foreign"))
        self.assertEqual(self.row()["state"],"check")
        self.e.stop.set()
        self.e.review_tracking(self.r,self.q)
        self.assertEqual(self.row()["state"],"check")

    def test_foreign_turn_and_stale_row_cannot_change_history(self):
        self.mark_legacy()
        before=self.row()
        self.assertFalse(self.db.restore_tracking(dict(before,turn_id="other")))
        self.assertFalse(self.db.restore_tracking(dict(before,thread_id="other")))
        self.db.change(self.job,"check",note="人工核对")
        self.assertFalse(self.db.restore_tracking(before))
        self.assertEqual(self.db.recoveries(0),{"需核对":1})

    def test_unresolved_submission_cannot_be_recovered_by_status(self):
        other=base.Tests.add(self,"pending")
        self.db.change(other,"wait",state="sending")
        self.db.prepare_receipt(other,"pending","old","continue",native_queue=True)
        self.db.change(other,"sending",state="check",note=LEGACY_CONFLICT)
        row=next(j for j in self.db.jobs() if j["id"]==other)
        self.assertFalse(self.db.restore_tracking(row))
        self.e.review_tracking(self.r,self.q)
        self.assertIsNotNone(self.db.receipt_status(other))
        self.assertFalse(self.r.sent)

    def test_corrupt_tail_or_missing_file_never_claims_manual_stop(self):
        self.write(("task_started","live",-45))
        with self.path.open("ab") as f:
            f.write(b"{")
        self.assertIsNone(self.e.turn_still_open(self.row()))
        self.e.watch.rollout=lambda *_:None
        self.assertIsNone(self.e.turn_still_open(self.row()))


class OpeningRecheck(unittest.TestCase):
    setUp, tearDown = base.Tests.setUp, base.Tests.tearDown

    def test_business_reservation_while_opening_is_being_checked(self):
        self.r.state="idle"
        original=self.r.trigger
        def collision(*args,**kwargs):
            self.e.business_admitted_until=self.clock+3
            return original(*args,**kwargs)
        self.r.trigger=collision
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,0)
        self.assertFalse(self.db.openings())
        self.assertLessEqual(self.e.next_opening,self.clock+3)
        self.assertLessEqual(self.e.next_read,self.clock+3)
        self.r.trigger=original
        self.clock+=4
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)

    def test_other_work_starts_window_during_preflight(self):
        self.r.state="idle"
        original=self.r.trigger
        def change(*args,**kwargs):
            self.r.state="active"
            return original(*args,**kwargs)
        self.r.trigger=change
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,0)
        self.assertFalse(self.db.openings())
        self.assertFalse(any("RuntimeError" in str(row) for row in self.db.events()))
