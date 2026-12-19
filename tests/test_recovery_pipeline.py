"""Offline exercise from a saved desktop interruption through turn monitoring."""
import json
from pathlib import Path
import sqlite3
import unittest
import os
from unittest.mock import patch
from ccc import sessions
from ccc.engine import Engine
from ccc.store import Store
from ccc.detect import Watch
from tests import test_engine as base, test_sessions as fixtures


class LocalServer(base.Driver):
    def __init__(self,cwd):
        super().__init__()
        self.cwd=cwd
        self.state="blocked"
        self.latest=fixtures.turn(error={"codexErrorInfo":"usageLimitExceeded"})
        self.permission="never"

    def call(self,method,params=None,timeout=30):
        if method=="account/rateLimits/read":
            return {"accountId":"owner"}
        if method=="thread/read":
            return fixtures.thread_read(cwd=self.cwd)
        if method=="thread/turns/list":
            return fixtures.turns_page(self.latest)
        if method=="thread/resume":
            assert fixtures.no_permission_overrides(params)
            return dict(fixtures.resumed(cwd=self.cwd),approvalPolicy=self.permission)
        if method=="turn/start":
            assert params["clientUserMessageId"] and fixtures.no_permission_overrides(params)
            self.sent.append(params)
            self.latest=fixtures.turn("new","inProgress")
            return {"turn":self.latest}
        raise AssertionError(method)

    def read(self,rpc,pool):
        return dict(super().read(rpc,pool),five_used=100 if self.state=="blocked" else 1,
                    week_used=50,week_reset=1800450000,five_reset=1800018150)


class Pipeline(unittest.TestCase):
    def setUp(self):
        base.Tests.setUp(self)
        self.root=Path(self.tmp.name)
        if os.name!="nt":
            # Native Windows paths are tested separately with explicit Windows strings.
            # Simulate path comparison for Linux-owned temporary SQLite fixtures only.
            from ccc import paths
            base_key=paths.key
            def fixture_key(value):
                if isinstance(value,str) and value.startswith(self.root.as_posix()):
                    return os.path.normpath(value)
                return base_key(value)
            replacement=patch.object(paths,"key",fixture_key)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.r=LocalServer(str(self.root))
        self.launch()
        self.db.set(timer=False,measure_agents=False,since=self.clock-1,only_listed=True,
                    allow_threads=[fixtures.THREAD_ID])
        path=self.root/"sessions"/("rollout-"+fixtures.THREAD_ID+".jsonl")
        path.parent.mkdir()
        events=[dict(type="token_count",rate_limits={"limit_id":"codex","primary":{"used_percent":100,
                    "resets_at":self.clock+7200}}),
                dict(type="task_complete",completed_at=self.clock,turn_id=fixtures.TURN_ID,
                    error={"codex_error_info":"usage_limit_exceeded"})]
        path.write_text("".join(json.dumps(dict(type="event_msg",payload=p))+"\n" for p in events))
        db=sqlite3.connect(self.root/"state_5.sqlite")
        try:
            db.execute("""create table threads(id,rollout_path,cwd,model,reasoning_effort,
                updated_at_ms,name,archived,source,model_provider,creator_account_id,updated_at,
                thread_source,sandbox_policy,approval_mode)""")
            prefix="\\\\?\\" if os.name=="nt" else ""
            db.execute("insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (fixtures.THREAD_ID,prefix+str(path),prefix+str(self.root),fixtures.MODEL,
                    fixtures.EFFORT,self.clock*1000,"job",0,"vscode","openai","owner",self.clock,
                    "user",json.dumps({"type":"disabled"}),"never"))
            db.commit()
        finally:
            db.close()

    tearDown=base.Tests.tearDown

    def launch(self):
        self.e=Engine(self.db,self.r,self.r,sessions,lambda:self.clock)
        self.e.watch=Watch(self.root)
        self.e.next_context=self.clock+86400

    def restart_before_reset(self):
        self.e.step()
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["due"],self.clock+7200)
        self.assertFalse(self.r.sent)
        self.e.release()
        self.db.close()
        self.db=Store(self.path)
        self.clock+=90
        self.launch()
        self.r.state="active"

    def test_early_recovery_across_restart(self):
        self.restart_before_reset()
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertEqual(self.r.sent[0]["threadId"],fixtures.THREAD_ID)
        self.assertEqual(self.r.sent[0]["cwd"],str(self.root))
        self.r.latest=fixtures.turn("new","completed")
        self.clock+=20
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"done")
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(len(self.db.jobs()),1)

    def test_recovery_after_window_boundary_finds_old_all_thread_turn_and_sends_once(self):
        # A local rollout retains exactly the started turn but loses the terminal
        # quota error. CCC sampled the exhausted account before sleeping; no job
        # exists until the same account's available quota is observed.
        rollout=self.root/"sessions"/("rollout-"+fixtures.THREAD_ID+".jsonl")
        rollout.write_text(json.dumps({"type":"event_msg","payload":{
            "type":"task_started","turn_id":fixtures.TURN_ID}})+"\n",encoding="utf-8")
        self.db.set(template="Use the saved continuation exactly once.",only_listed=False,allow_threads=[])
        self.e.step()
        self.assertEqual(self.db.get("quota")["five_used"],100)
        self.assertEqual(self.db.jobs(),[])
        self.assertFalse(self.r.sent)
        self.e.release()
        self.db.close()
        self.clock+=5*3600
        self.db=Store(self.path)
        self.launch()
        self.r.state="active"
        self.e.step()
        self.assertEqual(self.db.get("resume_probe")["account"],"a")
        self.e.step()
        self.assertEqual(len(self.db.jobs()),1)
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"],row["turn_id"]),
                         ("wait","not_sent",fixtures.TURN_ID))
        self.clock=row["due"]+1
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
        self.assertEqual(self.r.sent[0]["threadId"],fixtures.THREAD_ID)
        self.assertEqual(self.r.sent[0]["input"],[
            {"type":"text","text":"Use the saved continuation exactly once."}])
        self.r.latest=fixtures.turn("new","completed")
        self.clock+=20
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"done")
        self.clock+=120
        self.e.step()
        self.assertEqual(len(self.db.jobs()),1)
        self.assertEqual(len(self.r.sent),1)

    def test_settings_changed_do_not_send(self):
        self.restart_before_reset()
        self.r.permission="on-request"
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"check")
        self.assertFalse(self.r.sent)

    def test_user_advanced_conversation_do_not_send(self):
        self.restart_before_reset()
        self.r.latest=fixtures.turn("manual","completed")
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"stop")
        self.assertFalse(self.r.sent)

    def set_local_approval(self,approval):
        from contextlib import closing
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db:
            db.execute("update threads set approval_mode=? where id=?",(approval,fixtures.THREAD_ID,))
            db.commit()

    def test_approved_new_permissions_send_once_after_restart(self):
        self.restart_before_reset()
        original=self.db.jobs()[0]["permission_fingerprint"]
        self.assertIsNotNone(original)
        self.set_local_approval("on-request")
        self.r.permission="on-request"
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"]),("running","accepted"))
        self.assertEqual(row["permission_fingerprint"],original)
        self.assertEqual([p["threadId"] for p in self.r.sent],[fixtures.THREAD_ID])
        self.assertIsNone(self.db.receipt_status(row["id"]))
        self.e.step()
        self.assertEqual(len(self.r.sent),1)

    def test_change_during_load_retries_without_sending_then_uses_current_grant(self):
        self.restart_before_reset()
        call=self.r.call
        def changed(method,params=None,timeout=30):
            reply=call(method,params,timeout)
            if method=="thread/resume":
                self.set_local_approval("on-request")
                self.r.permission="on-request"
            return reply
        with patch.object(self.r,"call",side_effect=changed):
            self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"]),("wait","not_sent"))
        self.assertFalse(self.r.sent)
        self.assertIsNone(self.db.receipt_status(row["id"]))
        self.clock=row["due"]+1
        self.e.step()
        self.assertEqual([p["threadId"] for p in self.r.sent],[fixtures.THREAD_ID])

    def test_different_account_cannot_send(self):
        self.restart_before_reset()
        self.r.acct="different"
        with self.assertRaises(PermissionError):
            self.e.step()
        self.assertFalse(self.r.sent)

    def test_preset_only_to_original_thread(self):
        self.restart_before_reset()
        self.db.set(template="预设续作提示，不覆盖任何权限。")
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
        request=self.r.sent[0]
        self.assertEqual(request["threadId"],fixtures.THREAD_ID)
        self.assertEqual(request["input"],[{"type":"text","text":"预设续作提示，不覆盖任何权限。"}])
        self.assertTrue(fixtures.no_permission_overrides(request))

    def test_legacy_wait_with_no_historical_fingerprint_reads_current_grant(self):
        self.restart_before_reset()
        # Only a still-eligible waiting job may resume. Old check/cancel jobs
        # and unknown submissions remain blocked by the normal dispatch gate.
        with self.db.lock, self.db.db:
            self.db.db.execute("update jobs set permission_fingerprint=null where state='wait'")
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"running")
        self.assertEqual(len(self.r.sent),1)

    def set_local_sandbox(self,policy):
        from contextlib import closing
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as db:
            db.execute("update threads set sandbox_policy=? where id=?",(json.dumps(policy),fixtures.THREAD_ID))
            db.commit()

    @staticmethod
    def readonly_policy():
        return {"type":"managed","network":"restricted","file_system":{"type":"restricted","entries":[
            {"access":"read","path":{"type":"special","value":{"kind":"root"}}}
        ]}}

    def test_user_grants_full_access_on_original_then_message_uses_native_current_mode(self):
        self.set_local_sandbox(self.readonly_policy())
        self.restart_before_reset()
        # Simulated explicit desktop user grant: backend confirms the new state,
        # and our send contains no permission changes.
        self.set_local_sandbox({"type":"disabled"})
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["submission"],"accepted")
        self.assertEqual(len(self.r.sent),1)
        self.assertTrue(fixtures.no_permission_overrides(self.r.sent[0]))

    def test_user_switches_to_readonly_but_server_returns_broader_defaults(self):
        self.restart_before_reset()
        self.set_local_sandbox(self.readonly_policy())
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual((row["state"],row["submission"]),("check","not_sent"))
        self.assertFalse(self.r.sent)
        self.assertIsNone(self.db.receipt_status(row["id"]))

    def test_exhaustion_recovery_probe_hint_survives_restart(self):
        self.restart_before_reset()
        self.e.step()
        hint=self.db.get("resume_probe")
        self.assertEqual((hint["account"],hint["pool"]),("a","codex"))
        self.assertGreater(hint["until"],self.clock)
        self.e.release()
        self.db.close()
        self.db=Store(self.path)
        self.assertEqual(self.db.get("resume_probe"),hint)
