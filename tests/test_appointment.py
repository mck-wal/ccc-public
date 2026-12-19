"""New appointments use the official RPC lifecycle with no live model calls."""
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ccc import appointment, sessions
from ccc.engine import Engine
from ccc.backup import snapshot
from ccc.rpc import RpcError
from ccc.restore import apply, preview
from ccc.store import Store
from tests.test_engine import Driver
from tests.test_sessions import CWD, EFFORT, MODEL, THREAD_ID, NEW_TURN_ID, FakeRpc


def metadata(*, cwd=CWD, model=MODEL, effort=EFFORT, **changes):
    thread = dict(id=THREAD_ID, cwd=cwd, model=model, reasoningEffort=effort,
                  modelProvider="openai", ephemeral=False, path=None, preview="",
                  turns=[], status={"type":"idle"})
    thread.update(changes)
    return {"thread":thread}


def started(*, cwd=CWD, model=MODEL, effort=EFFORT, **changes):
    result = dict(metadata(cwd=cwd, model=model, effort=effort), cwd=cwd, model=model,
                  modelProvider="openai", reasoningEffort=effort,
                  sandbox={"type":"workspaceWrite"}, approvalPolicy="on-request",
                  approvalsReviewer="user")
    result.update(changes)
    return result


FRESH_THREAD_ID = "01a28f80-0101-7101-8101-0123456789ab"


def planned_path(cwd=CWD):
    return str(Path(cwd) / f"rollout-2026-12-20T02-12-00-{FRESH_THREAD_ID}.jsonl")


def fresh_metadata(*, cwd=CWD, model=MODEL, effort=EFFORT, **changes):
    return metadata(cwd=cwd, model=model, effort=effort,
                    **({"id": FRESH_THREAD_ID, "path": planned_path(cwd),
                        "canAcceptDirectInput": True} | changes))


def fresh_started(*, cwd=CWD, model=MODEL, effort=EFFORT):
    return started(cwd=cwd, model=model, effort=effort,
                   **fresh_metadata(cwd=cwd, model=model, effort=effort))


def not_materialized(thread_id=FRESH_THREAD_ID, *, code=-32600):
    return RpcError(f"Codex RPC thread/turns/list failed (code {code}): thread {thread_id} "
                    "is not materialized yet; thread/turns/list is unavailable before first user message")


class NativeProtocolTests(unittest.TestCase):
    def test_default_unmaterialized_starts_once_on_same_process_without_model_title_or_effort_override(self):
        rpc=FakeRpc(**{"thread/start":[started()],"thread/read":[metadata()],
                       "turn/start":[{"turn":{"id":NEW_TURN_ID}}]})
        journal=[]
        rpc.on_created=lambda tid:journal.append(("created",tid))
        rpc.before_turn=lambda:journal.append(("receipt",THREAD_ID)) or "message-nonce"
        self.assertEqual(sessions.create_appointment(rpc,"",CWD,"",""),THREAD_ID)
        result=sessions.send_appointment(rpc,THREAD_ID,"测试正文",MODEL,EFFORT,CWD,
                                         inherit_model=True,inherit_effort=True)
        self.assertEqual(result,{"thread_id":THREAD_ID,"turn_id":NEW_TURN_ID})
        self.assertEqual(journal,[("created",THREAD_ID),("receipt",THREAD_ID)])
        self.assertEqual([name for name,_ in rpc.calls],["thread/start","thread/read","turn/start"])
        self.assertNotIn("model",rpc.calls[0][1])
        self.assertNotIn("model",rpc.calls[-1][1])
        self.assertNotIn("effort",rpc.calls[-1][1])
        self.assertEqual(rpc.calls[-1][1]["clientUserMessageId"],"message-nonce")

    def test_new_marker_is_bound_to_exact_connection_not_inferred_from_empty_metadata(self):
        rpc=FakeRpc(**{"thread/start":[started()]})
        sessions.create_appointment(rpc,"",CWD,"","")
        other=FakeRpc(**{"thread/read":[metadata()]})
        with self.assertRaisesRegex(ValueError,"prove"):
            sessions.send_appointment(other,THREAD_ID,"x",MODEL,EFFORT,CWD,
                                      inherit_model=True,inherit_effort=True)
        self.assertEqual([name for name,_ in other.calls],["thread/read"])

    def test_empty_history_rpc_error_is_not_treated_as_approved_send(self):
        class BrokenHistory(FakeRpc):
            def call(self,method,params=None,timeout=30):
                if method=="thread/turns/list":
                    self.calls.append((method,params))
                    raise RpcError("unmaterialized (code -32600)")
                return super().call(method,params,timeout=timeout)
        rpc=BrokenHistory(**{"thread/start":[started()],"thread/read":[metadata(path="planned-path")]})
        sessions.create_appointment(rpc,"",CWD,"","")
        with self.assertRaises(RpcError):
            sessions.send_appointment(rpc,THREAD_ID,"x",MODEL,EFFORT,CWD,
                                      inherit_model=True,inherit_effort=True)
        self.assertEqual([name for name,_ in rpc.calls],["thread/start","thread/read","thread/turns/list"])

    def test_other_input_default_model_switch_or_empty_permission_result_fail_closed(self):
        for case in (metadata(preview="manual"), metadata(status={"type":"active"}),
                     metadata(model="gpt-fallback"),metadata(modelProvider="custom")):
            with self.subTest(case=case):
                rpc=FakeRpc(**{"thread/start":[started()],"thread/read":[case]})
                sessions.create_appointment(rpc,"",CWD,"","")
                with self.assertRaises(ValueError):
                    sessions.send_appointment(rpc,THREAD_ID,"x",MODEL,EFFORT,CWD,
                                              inherit_model=True,inherit_effort=True)
                self.assertEqual([name for name,_ in rpc.calls],["thread/start","thread/read"])
        rpc=FakeRpc(**{"thread/start":[started(approvalPolicy="not-verified")]})
        with self.assertRaises(PermissionError):
            sessions.create_appointment(rpc,"",CWD,"","")

    def test_explicit_configuration_and_title_follow_a_successful_receipt(self):
        rpc=FakeRpc(**{"thread/start":[started()],"thread/settings/update":[{}],"thread/read":[metadata()],
                       "turn/start":[{"turn":{"id":NEW_TURN_ID}}],"thread/name/set":[{}]})
        sessions.create_appointment(rpc,"显示名",CWD,MODEL,EFFORT)
        sessions.send_appointment(rpc,THREAD_ID,"x",MODEL,EFFORT,CWD,
                                  inherit_model=False,inherit_effort=False)
        sessions.name_appointment(rpc,THREAD_ID,"显示名")
        self.assertEqual([name for name,_ in rpc.calls],["thread/start","thread/settings/update",
                                    "thread/read","turn/start","thread/name/set"])
        self.assertEqual(rpc.calls[0][1]["model"],MODEL)
        self.assertEqual(rpc.calls[-2][1]["effort"],EFFORT)
        self.assertEqual(rpc.calls[-1][1]["name"],"显示名")

    def test_planned_path_and_exact_unmaterialized_error_can_send_first_turn_once(self):
        rpc = FakeRpc(**{"thread/start": [fresh_started()], "thread/settings/update": [{}],
                         "thread/read": [fresh_metadata(), fresh_metadata()],
                         "thread/turns/list": [not_materialized(), not_materialized()],
                         "turn/start": [{"turn": {"id": NEW_TURN_ID}}]})
        journal = []
        rpc.on_created = lambda tid: journal.append(("created", tid))
        rpc.before_turn = lambda: journal.append(("receipt", FRESH_THREAD_ID)) or "message-nonce"
        self.assertEqual(sessions.create_appointment(rpc, "", CWD, MODEL, EFFORT), FRESH_THREAD_ID)
        effective = sessions.appointment_settings(rpc, FRESH_THREAD_ID, MODEL, EFFORT, CWD)
        self.assertTrue(effective["unmaterialized"])
        result = sessions.send_appointment(rpc, FRESH_THREAD_ID, "测试正文", MODEL, EFFORT, CWD,
                                           inherit_model=False, inherit_effort=False)
        self.assertEqual(result, {"thread_id": FRESH_THREAD_ID, "turn_id": NEW_TURN_ID})
        self.assertEqual(journal, [("created", FRESH_THREAD_ID), ("receipt", FRESH_THREAD_ID)])
        self.assertEqual([name for name, _ in rpc.calls],
                         ["thread/start", "thread/settings/update", "thread/read", "thread/turns/list",
                          "thread/read", "thread/turns/list", "turn/start"])
        self.assertEqual(rpc.calls[-1][1]["clientUserMessageId"], "message-nonce")
        self.assertEqual(rpc.calls[-1][1]["input"][0]["text"], "测试正文")

    def test_planned_path_never_overrides_unknown_error_or_unverified_fresh_state(self):
        cases = (
            ("different RPC connection", fresh_metadata(), not_materialized(), False),
            ("different error thread", fresh_metadata(), not_materialized("another-id"), True),
            ("wrong code", fresh_metadata(), not_materialized(code=-32603), True),
            ("different error text", fresh_metadata(), RpcError(
                "Codex RPC thread/turns/list failed (code -32600): history busy"), True),
            ("transport error", fresh_metadata(), sessions.TransportError(str(not_materialized())), True),
            ("different live thread", fresh_metadata(id="another-id"), not_materialized(), True),
            ("different path", fresh_metadata(path=planned_path(CWD)+".other"), not_materialized(), True),
            ("different model", fresh_metadata(model="gpt-fallback"), not_materialized(), True),
            ("non-idle", fresh_metadata(status={"type": "active"}), not_materialized(), True),
            ("preview populated", fresh_metadata(preview="manual input"), not_materialized(), True),
            ("existing turns", fresh_metadata(turns=[{"id": NEW_TURN_ID}]), not_materialized(), True),
            ("input denied", fresh_metadata(canAcceptDirectInput=False), not_materialized(), True),
            ("input unknown", fresh_metadata(canAcceptDirectInput=None), not_materialized(), True),
        )
        for description, snapshot, error, same_connection in cases:
            with self.subTest(description):
                creator = FakeRpc(**{"thread/start": [fresh_started()],
                                     "thread/settings/update": [{}]})
                sessions.create_appointment(creator, "", CWD, MODEL, EFFORT)
                rpc = creator if same_connection else FakeRpc()
                rpc.responses.update({"thread/read": [snapshot], "thread/turns/list": [error]})
                with self.assertRaises((ValueError, RpcError)):
                    sessions.send_appointment(rpc, FRESH_THREAD_ID, "正文", MODEL, EFFORT, CWD,
                                              inherit_model=False, inherit_effort=False)
                self.assertFalse(any(name in {"turn/start", "thread/resume"} for name, _ in rpc.calls))


class LocalDefaultsTests(unittest.TestCase):
    def test_directory_sources_do_not_guess_from_recency_or_swap_invalid_project(self):
        with tempfile.TemporaryDirectory() as root:
            fallback=appointment.preferred_directory(home=root)
            self.assertEqual(Path(fallback),Path(root)/"Documents"/"Codex")
            self.assertEqual(appointment.directory(root),root)
            self.assertEqual(appointment.preferred_directory(configured=root,home=root),root)
            missing=str(Path(root)/"missing")
            self.assertEqual(appointment.preferred_directory(missing,root),missing)
            for invalid in (missing,"relative",r"\\server\share"):
                with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                    appointment.directory(invalid)

    def test_queue_only_title_and_default_model_labels(self):
        self.assertEqual(appointment.title_preview({"title":"","prompt":"\n部署新版 CCC\n私密细节"}),"部署新版 CCC")
        self.assertEqual(appointment.title_preview({"title":"手填","prompt":"不显示"}),"手填")
        self.assertEqual(appointment.model_label({"model":""}),"Codex 默认")

    def test_new_blank_settings_restore_as_paused_and_existing_overrides_remain_exact(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)
            source=Store(p/"source.sqlite")
            target=Store(p/"target.sqlite")
            try:
                source.set(account="a")
                target.set(account="a",appointment_default_cwd=root)
                source.add("","新预约",root,"","")
                source.add("旧名称","旧预约",root,MODEL,EFFORT)
                source.add("网页预约","测试 Web 保存",root,"chatgpt-web/new-model","low")
                snapshot(source.path,p/"backup.sqlite")
                rows,_=preview(target,p/"backup.sqlite")
                self.assertEqual(apply(target,rows),3)
                self.assertEqual([(j["title"],j["model"],j["effort"],j["state"]) for j in target.jobs()],
                                 [("","","","pause"),("旧名称",MODEL,EFFORT,"pause"),
                                  ("网页预约","chatgpt-web/new-model","low","pause")])
                self.assertEqual(target.get("appointment_default_cwd"),root)
            finally:
                source.close()
                target.close()


class WireDriver(Driver):
    def __init__(self,cwd,db):
        super().__init__()
        self.cwd=cwd
        self.db=db
        self.rpc_calls=[]
        self.used=0
        self.actual_model=MODEL
        self.fail_send=False
        self.planned=False

    def fetch_catalog(self,rpc):
        return {MODEL:[EFFORT]}

    def read(self,rpc,pool):
        return dict(super().read(rpc,pool),five_used=self.used)

    def call(self,method,params=None,timeout=30):
        self.rpc_calls.append((method,params))
        if method=="account/rateLimits/read":
            return {"accountId":"owner"}
        if method=="thread/start":
            if self.planned:
                return fresh_started(cwd=self.cwd, model=self.actual_model)
            return started(cwd=self.cwd,model=self.actual_model)
        if method=="thread/settings/update" and self.planned:
            return {}
        if method=="thread/read":
            if self.planned:
                return fresh_metadata(cwd=self.cwd, model=self.actual_model)
            return metadata(cwd=self.cwd,model=self.actual_model)
        if method=="thread/turns/list" and self.planned:
            raise not_materialized()
        if method=="turn/start":
            j=self.db.jobs()[0]
            if (self.db.db.execute("select nonce from pending_receipts where job=?",(j["id"],)).fetchone()[0]
                    != params["clientUserMessageId"] or j["submission"]!="unknown" or j["model"]!=MODEL
                    or j["effort"]!=EFFORT):
                raise AssertionError("durable receipt and actual settings must precede the model request")
            if self.fail_send:
                raise sessions.TransportError("response lost after first write")
            return {"turn":{"id":NEW_TURN_ID}}
        raise AssertionError(method)


class NativeQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=Store(Path(self.tmp.name)/"queue.sqlite")
        self.db.set(account="a",queue=True,wrap_enabled=False)
        self.clock=1_800_000_000
        self.driver=WireDriver(self.tmp.name,self.db)
        self.e=Engine(self.db,self.driver,self.driver,sessions,lambda:self.clock)
        self.e.watch=SimpleNamespace()
        self.platform=patch("ccc.sessions._same_path",side_effect=lambda x,y:x==y)
        self.platform.start()
    def tearDown(self):
        self.platform.stop()
        self.e.release()
        self.db.close()
        self.tmp.cleanup()

    def test_quota_gate_then_real_default_simulation_one_nonce_and_periodic_defaults(self):
        rowid=self.db.add("","周期任务",self.tmp.name,"","",pattern="daily",due=self.clock,remaining=2)
        self.db.set(reserves={MODEL:[20,0]})
        self.driver.used=88
        self.e.dispatch(self.db.jobs()[0])
        j=self.db.jobs()[0]
        self.assertEqual(j["state"],"wait")
        self.assertEqual(j["thread_id"],THREAD_ID)
        self.assertIn("保留",j["note"])
        self.assertFalse(any(m=="turn/start" for m,_ in self.driver.rpc_calls))
        # Normal polling must retain the connection marker for this zero-turn reservation.
        self.e.next_read=self.clock+600
        self.e.step()
        self.assertIs(self.e.client,self.driver)
        self.clock+=61
        self.driver.used=20
        self.e.dispatch(self.db.jobs()[0])
        j=self.db.jobs()[0]
        self.assertEqual((j["state"],j["model"],j["effort"],j["turn_id"]),
                         ("running",MODEL,EFFORT,NEW_TURN_ID))
        self.assertEqual(sum(m=="thread/start" for m,_ in self.driver.rpc_calls),1)
        self.assertEqual(sum(m=="turn/start" for m,_ in self.driver.rpc_calls),1)
        self.assertFalse(any(m=="thread/name/set" for m,_ in self.driver.rpc_calls))
        self.assertTrue(self.db.change(rowid,"running",state="done"))
        [next_job]=[j for j in self.db.jobs() if j["id"]!=rowid]
        self.assertEqual((next_job["title"],next_job["model"],next_job["effort"]),("","",""))

    def test_ambiguous_first_write_has_receipt_and_no_retry(self):
        self.db.add("","测试",self.tmp.name,"","")
        self.driver.fail_send=True
        self.e.dispatch(self.db.jobs()[0])
        j=self.db.jobs()[0]
        self.assertEqual((j["state"],j["submission"]),("check","unknown"))
        self.assertFalse(self.db.action(j["id"],"wait"))
        self.e.dispatch(j)
        self.assertEqual(sum(m=="turn/start" for m,_ in self.driver.rpc_calls),1)

    def test_explicit_appointment_blocks_without_quota_then_sends_once_at_recovery(self):
        rowid = self.db.add("", "测试五小时恢复后的正文", self.tmp.name, MODEL, EFFORT)
        self.driver.planned = True
        self.driver.state = "blocked"
        self.e.schedule(self.driver)
        blocked = self.db.jobs()[0]
        self.assertEqual((blocked["id"], blocked["state"], blocked["thread_id"]),
                         (rowid, "wait", ""))
        self.assertFalse(any(m in ("thread/start", "turn/start") for m, _ in self.driver.rpc_calls))
        self.driver.state = "active"
        self.clock += 301
        self.e.schedule(self.driver)
        self.e.schedule(self.driver)
        job = self.db.jobs()[0]
        self.assertEqual((job["state"], job["thread_id"], job["turn_id"], job["sent"]),
                         ("running", FRESH_THREAD_ID, NEW_TURN_ID, "测试五小时恢复后的正文"))
        self.assertEqual(sum(m == "thread/start" for m, _ in self.driver.rpc_calls), 1)
        self.assertEqual(sum(m == "turn/start" for m, _ in self.driver.rpc_calls), 1)

    def test_explicit_web_appointment_never_opens_native_connection(self):
        self.db.add("", "测试", self.tmp.name, "chatgpt-web/model-next", "low")
        self.e.dispatch(self.db.jobs()[0])
        job = self.db.jobs()[0]
        self.assertEqual((job["state"], job["model"], job["thread_id"]),
                         ("pause","chatgpt-web/model-next",""))
        self.assertIn("正文未发送", job["note"])
        self.assertEqual(self.driver.rpc_calls, [])

    def test_workspace_default_web_route_stops_before_thread_creation(self):
        self.db.add("", "测试", self.tmp.name, "", "")
        self.driver.configured_appointment_model=lambda *_: "chatgpt-web/model-next"
        self.e.dispatch(self.db.jobs()[0])
        job = self.db.jobs()[0]
        self.assertEqual((job["state"], job["model"], job["thread_id"]),("pause","",""))
        self.assertFalse(any(m.startswith(("thread/","turn/")) for m,_ in self.driver.rpc_calls))

    def test_catalog_account_invalidation_clears_native_and_web_snapshot(self):
        from ccc.catalog import Catalog
        c=Catalog()
        c.update({MODEL:[EFFORT]})
        c.default=MODEL
        c.web["chatgpt-web/model-next"]=["low"]
        c.labels["chatgpt-web/model-next"]="Web label"
        self.e._save_catalog(c)
        self.assertEqual(self.db.get("catalog_web"),c.web)
        self.assertEqual(self.db.get("catalog_labels"),c.labels)
        self.assertEqual(self.db.get("catalog_account"),"a")
        self.assertEqual(self.db.get("catalog_default"),MODEL)
        self.e.invalidate_account()
        self.assertEqual(tuple(self.db.get(k) for k in ("catalog","catalog_web","catalog_labels","catalog_account","catalog_default")),
                         ({},{},{},"",""))

    def test_configuration_unknown_or_invalid_directory_does_not_submit(self):
        self.db.add("","测试",str(Path(self.tmp.name)/"missing"),"","")
        j=self.db.jobs()[0]
        self.e.dispatch(j)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.assertEqual(self.driver.rpc_calls,[])
        self.db.edit(j["id"],cwd=self.tmp.name)
        self.assertTrue(self.db.action(j["id"],"wait"))
        self.driver.actual_model="chatgpt-web/gpt-6.2-sol"
        self.e.dispatch(self.db.jobs()[0])
        self.assertFalse(any(m=="turn/start" for m,_ in self.driver.rpc_calls))


if __name__=="__main__":
    unittest.main()
