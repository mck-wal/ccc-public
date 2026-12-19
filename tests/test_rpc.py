"""Offline tests for the Codex app-server RPC wrapper."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest import mock

from ccc import rpc


_OPENING_SAFE_PREFLIGHT = ["config/read", "mcpServerStatus/list", "account/read", "account/rateLimits/read"]


class _FakeStdout:
    def __init__(self):
        self.lines = queue.Queue()

    def __iter__(self):
        return self

    def __next__(self):
        line = self.lines.get()
        if line is None:
            raise StopIteration
        return line

    def push(self, value):
        self.lines.put(json.dumps(value) + "\n")

    def close(self):
        self.lines.put(None)


class _FakeStdin:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def write(self, text):
        message = json.loads(text)
        self.process.received.append(message)
        method = message.get("method")
        if method == "initialize":
            self.process.stdout.push({"id": message["id"], "result": {"platformOs": "windows"}})
        elif method == "echo":
            self.process.stdout.push({"method": "test/notice", "params": {"nested": {"ok": True}}})
            self.process.stdout.push({"id": message["id"], "result": {"echo": message.get("params")}})
        elif method == "request-test":
            self.process.stdout.push({"id": "approval-1", "method": "item/commandExecution/requestApproval", "params": {"command": "test"}})
            self.process.stdout.push({"id": message["id"], "result": {"accepted": True}})
        return len(text)

    def flush(self):
        return None

    def close(self):
        if not self.closed:
            self.closed = True
            self.process.stdout.close()
            self.process.exited = True


class _FakeProcess:
    def __init__(self):
        self.stdout = _FakeStdout()
        self.stderr = io.StringIO("")
        self.received = []
        self.exited = False
        self.stdin = _FakeStdin(self)

    def poll(self):
        return 0 if self.exited else None

    def wait(self, timeout=None):
        self.exited = True
        return 0

    def terminate(self):
        self.exited = True
        self.stdout.close()

    def kill(self):
        self.exited = True
        self.stdout.close()


class RpcTests(unittest.TestCase):
    def test_default_command_keeps_integrations_enabled(self):
        command = rpc._command(Path(r"C:\\WindowsApps\\OpenAI.Codex_x\\app\\resources\\codex.exe"), False)
        self.assertEqual(command[-2:], ["app-server", "--stdio"])
        self.assertNotIn("--disable", command)

    def test_isolated_command_disables_hooks_plugins_apps_and_each_mcp(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text(
                '[mcp_servers.alpha]\ncommand="ignored-secret-value"\n'
                '[mcp_servers."beta"]\n'
                '[mcp_servers.alpha.env]\n',
                encoding="utf-8",
            )
            with mock.patch.object(rpc, "_configured_mcp_names", return_value=["alpha", "beta"]):
                command = rpc._command(Path(r"C:\\WindowsApps\\OpenAI.Codex_x\\app\\resources\\codex.exe"), True, True)
        self.assertIn("--disable", command)
        self.assertIn("hooks", command)
        self.assertIn("plugins", command)
        self.assertIn("apps", command)
        self.assertIn("mcp_servers.alpha.enabled=false", command)
        self.assertIn("mcp_servers.beta.enabled=false", command)
        self.assertNotIn("ignored-secret-value", command)

    def test_background_poll_has_no_opening_only_flags(self):
        with mock.patch.object(rpc,"_background_mcp_names",return_value=["normal"]):
            cmd=rpc._command(Path("codex.exe"),True)
        self.assertIn("mcp_servers.normal.enabled=false",cmd)
        self.assertNotIn("mcp_servers={}",cmd)
        self.assertFalse(any(arg.startswith("features.") for arg in cmd))
        client=rpc.Rpc(isolated=True)
        self.assertFalse(client.opening)

    def test_inline_mcp_config_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text("mcp_servers = { alpha = {} }\n", encoding="utf-8")
            with self.assertRaises(rpc.RpcError):
                rpc._configured_mcp_names(config)

    def test_toml_parser_covers_quoted_names_and_profile_mcp_tables(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text(
                '["mcp_servers"."alpha"]\ncommand="do-not-forward-this"\n'
                '[mcp_servers.beta]\ncommand="some-other-value"\n'
                '[profiles.work.mcp_servers.gamma]\ncommand="none"\n',
                encoding="utf-8",
            )
            self.assertEqual(rpc._configured_mcp_names(config), ["alpha","beta","gamma"])
            config.write_text('[mcp_servers."not.safe"]\ncommand="x"\n', encoding="utf-8")
            with self.assertRaises(rpc.OpeningConfigError):
                rpc._configured_mcp_names(config)

    def test_secret_redaction(self):
        value = rpc._safe_text("Authorization: Bearer abcdefghijklmnop api_key=secretvalue sk-abcdefghijk")
        self.assertNotIn("abcdefghijklmnop", value)
        self.assertNotIn("secretvalue", value)
        self.assertNotIn("sk-abcdefghijk", value)

    def test_rpc_context_initializes_calls_and_returns_complete_notifications(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "codex.exe"
            exe.write_bytes(b"fake")
            process = _FakeProcess()
            with mock.patch.object(rpc, "_official_candidate", return_value=exe.resolve()), mock.patch.object(
                rpc.subprocess, "Popen", return_value=process
            ):
                with rpc.Rpc(exe=exe) as client:
                    result = client.call("echo", {"value": 7})
                    self.assertEqual(result, {"echo": {"value": 7}})
                    event = client.next_event(timeout=1)
                    self.assertEqual(event, {"method": "test/notice", "params": {"nested": {"ok": True}}})
                    self.assertIsNone(client.next_event(timeout=0.01))
                    client.call("request-test")
                    self.assertTrue(
                        any(
                            message.get("id") == "approval-1"
                            and message.get("error", {}).get("code") == -32601
                            for message in process.received
                        )
                    )
                self.assertTrue(process.stdin.closed)
                self.assertEqual(process.received[0]["method"], "initialize")
                self.assertEqual(process.received[1], {"method": "initialized"})

    def test_model_selection_excludes_separate_bucket_and_prefers_low_effort(self):
        usage = {
            "rateLimitsByLimitId": {
                "codex": {},
                "other": {"normalModelSlug": "gpt-5-codex-mini"},
            }
        }
        catalog = {
            "data": [
                {
                    "id": "gpt-5-codex-mini",
                    "model": "gpt-5-codex-mini",
                    "displayName": "Codex mini",
                    "hidden": False,
                    "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                },
                {
                    "id": "gpt-5.1-codex-mini",
                    "model": "gpt-5.1-codex-mini",
                    "displayName": "Codex mini",
                    "hidden": False,
                    "supportedReasoningEfforts": [
                        {"reasoningEffort": "medium"},
                        {"reasoningEffort": "minimal"},
                        {"reasoningEffort": "low"},
                    ],
                },
            ]
        }
        self.assertEqual(
            rpc._select_low_cost_model(usage, catalog),
            {"model": "gpt-5.1-codex-mini", "effort": "minimal"},
        )

    @staticmethod
    def _verified_opening_response(cwd):
        return {
            "thread": {"id":"thread-123", "model":"gpt-5-codex-mini",
                       "modelProvider":"openai", "ephemeral":True, "environments":[], "turns":[]},
            "cwd":str(cwd), "model":"gpt-5-codex-mini", "modelProvider":"openai",
            "sandbox":{"type":"readOnly", "networkAccess":False},
            "approvalPolicy":"never", "activePermissionProfile":{"id":":read-only"},
            "runtimeWorkspaceRoots":[str(cwd)], "instructionSources":[],
        }

    def test_native_empty_roots_and_standard_global_instructions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp).resolve()
            response = self._verified_opening_response(cwd)
            response["runtimeWorkspaceRoots"] = []
            approved = Path(os.path.abspath(rpc._codex_home() / "AGENTS.md"))
            response["instructionSources"] = [str(approved)]
            self.assertEqual(rpc._verify_opening_thread(response, cwd, response["model"]), "thread-123")
            for sources in (None, [str(cwd / "AGENTS.md")], [str(approved), str(approved)]):
                with self.assertRaises(rpc.OpeningContextError):
                    rpc._verify_opening_thread(dict(response, instructionSources=sources), cwd, response["model"])
            for roots in (None, [str(cwd.parent)]):
                with self.assertRaises(rpc.OpeningWorkspaceError):
                    rpc._verify_opening_thread(dict(response, runtimeWorkspaceRoots=roots), cwd, response["model"])

    @staticmethod
    def _verified_opening_config():
        return {"config":{
            "mcp_servers":{},
            "features":dict.fromkeys(rpc._OPENING_HOST_FEATURES,False),
            "web_search":"disabled","notify":[],
            "skills":{"include_instructions":False},
        }}

    @staticmethod
    def _verified_opening_identity():
        return {"account":{"type":"chatgpt"},"userId":"fixture-user"}

    @staticmethod
    def _verified_opening_usage():
        return {"accountId":"fixture-account","ordinaryUsageAllowed":True,
                "rateLimitsByLimitId":{"codex":{}}}

    def _opening_fixture(self, cwd, response):
        client=mock.Mock(spec=rpc.Rpc)
        client.cwd=cwd
        client.isolated=True
        client.opening=True
        replies={
            "config/read":self._verified_opening_config(),
            "mcpServerStatus/list":{"data":[],"nextCursor":None},
            "account/read":self._verified_opening_identity(),
            "account/rateLimits/read":self._verified_opening_usage(),
            "model/list":{"data":[{"id":"gpt-5-codex-mini", "model":"gpt-5-codex-mini",
                                   "hidden":False,
                                   "supportedReasoningEfforts":[{"reasoningEffort":"low"}]}]},
            "thread/start":response,
        }
        def call(method,*_args,**_kw):
            if method not in replies:
                raise AssertionError(method)
            answer=replies[method]
            if callable(answer):
                return answer(*_args,**_kw)
            if isinstance(answer,Exception):
                raise answer
            return answer
        client.call.side_effect=call
        return client,replies

    @staticmethod
    def _opening_methods(client):
        return [args.args[0] for args in client.call.call_args_list]

    def test_missing_or_mismatched_metadata_stops_before_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            response=self._verified_opening_response(cwd)
            bad_responses=(
                (dict(response,model="different"), rpc.OpeningThreadError),
                ({k:v for k,v in response.items() if k!="modelProvider"}, rpc.OpeningThreadError),
                (dict(response,modelProvider="other"), rpc.OpeningThreadError),
                (dict(response,thread=dict(response["thread"],ephemeral=False)), rpc.OpeningThreadError),
                (dict(response,cwd=str(cwd.parent)), rpc.OpeningWorkspaceError),
                (dict(response,runtimeWorkspaceRoots=[str(cwd),str(cwd.parent)]), rpc.OpeningWorkspaceError),
                (dict(response,sandbox={"type":"workspaceWrite","networkAccess":False}), rpc.OpeningPermissionError),
                (dict(response,sandbox={"type":"readOnly","networkAccess":True}), rpc.OpeningPermissionError),
                (dict(response,sandbox={"type":"readOnly"}), rpc.OpeningPermissionError),
                (dict(response,approvalPolicy="on-request"), rpc.OpeningPermissionError),
                (dict(response,activePermissionProfile={"id":"unknown"}), rpc.OpeningPermissionError),
                (dict(response,instructionSources=["outside-AGENTS.md"]), rpc.OpeningContextError),
                ({k:v for k,v in response.items() if k!="instructionSources"}, rpc.OpeningContextError),
                (dict(response,thread=dict(response["thread"],environments=None)), rpc.OpeningContextError),
                (dict(response,thread=dict(response["thread"],environments=[{}])), rpc.OpeningContextError),
                (dict(response,thread=dict(response["thread"],turns=[{}])), rpc.OpeningContextError),
            )
            for bad, reason in bad_responses:
                with self.subTest(bad=bad,reason=reason):
                    client,_=self._opening_fixture(cwd,bad)
                    gate=mock.Mock()
                    with self.assertRaises(reason):
                        rpc.trigger(client,before_send=gate)
                    self.assertEqual(self._opening_methods(client),
                                     _OPENING_SAFE_PREFLIGHT+["model/list","thread/start"])
                    gate.assert_not_called()

    def test_unsigned_or_unsupported_configuration_never_discovers_mcp(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            base=self._verified_opening_config()["config"]
            for override in (
                None,
                self._verified_opening_config()["config"] | {"mcp_servers": None},
                {k:v for k,v in base.items() if k!="mcp_servers"},
                base | {"mcp_servers":{"unknown":{}}},
                base | {"mcp_servers":{"unknown":{"enabled":0}}},
                base | {"mcp_servers":{"unknown":{"enabled":True,"url":"https://fixture.invalid"}}},
                base | {"features":{k:v for k,v in base["features"].items() if k!="hooks"}},
                base | {"features":{**base["features"],"apps":True}},
                base | {"web_search":None},
                base | {"skills": {}},
                base | {"notify":["test-only"]},
            ):
                with self.subTest(override=override):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    replies["config/read"]={"config":override}
                    with self.assertRaises(rpc.OpeningConfigError):
                        rpc.trigger(client,before_send=lambda: None)
                    self.assertEqual(self._opening_methods(client),["config/read"])
            client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
            replies["config/read"]=rpc.RpcError("private fixture result")
            with self.assertRaises(rpc.OpeningConfigError) as exc:
                rpc.trigger(client,before_send=lambda: None)
            self.assertNotIn("private",str(exc.exception))

    @staticmethod
    def _disabled_mcp(name):
        return {
            "name":name, "environmentId":None, "runtimeStatus":None,
            "pluginId":None, "httpOrigin":None, "httpUrl":None, "serverInfo":None,
            "serverCapabilities":None, "toolListMeta":None, "toolsError":None,
            "tools":{}, "resources":[], "resourceTemplates":[],
            "authStatus":"unsupported",
        }

    def test_opening_accepts_only_exhaustive_inert_disabled_registrations_in_both_scopes(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
            replies["config/read"]["config"]["mcp_servers"]={
                "disabledA":{"enabled":False}, "disabledB":{"enabled":False},
            }
            replies["mcpServerStatus/list"]={
                "data":[self._disabled_mcp("disabledA"),self._disabled_mcp("disabledB")],
                "nextCursor":None,
            }
            replies["turn/start"]={"turn":{"id":"turn-1"}}
            gate=mock.Mock()
            self.assertEqual(rpc.trigger(client,before_send=gate)["turn_id"],"turn-1")
            gate.assert_called_once_with()
            calls=[c.args[1] for c in client.call.call_args_list if c.args[0]=="mcpServerStatus/list"]
            self.assertEqual(calls,[{"detail":"full","limit":50},
                                   {"detail":"full","limit":50,"threadId":"thread-123"}])
            self.assertEqual(self._opening_methods(client).count("turn/start"),1)

    def test_opening_rejects_partial_active_unknown_or_duplicate_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            idle=self._disabled_mcp("disabled")
            invalid_rows=[
                [idle, self._disabled_mcp("disabled")],
                [dict(idle,name="other")],
                [dict(idle,name="Disabled")],
            ]
            invalid_rows.extend([{key:value for key,value in idle.items() if key!=missing}]
                                for missing in idle)
            invalid_rows.extend([dict(idle,**{key:value})] for key,value in (
                ("tools", {"t":{}}), ("resources", [{"uri":"about:blank"}]),
                ("resourceTemplates", [{"uriTemplate":"urn:test:{id}"}]), ("tools",[]),
                ("resources",{}), ("resourceTemplates",None),
                ("authStatus","notLoggedIn"), ("runtimeStatus","failed"),
                ("environmentId","E"), ("pluginId","fixture"), ("serverCapabilities",{}),
                ("serverInfo",{}), ("toolListMeta",{}), ("toolsError","probe failed"),
                ("httpOrigin","https://fixture.invalid"), ("httpUrl","https://fixture.invalid"),
                ("unknownNullable",None), ("unknown",True),
            ))
            for rows in invalid_rows:
                with self.subTest(rows=rows):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    replies["config/read"]["config"]["mcp_servers"]={"disabled":{"enabled":False}}
                    replies["mcpServerStatus/list"]={"data":rows,"nextCursor":None}
                    gate=mock.Mock()
                    with self.assertRaises(rpc.OpeningInventoryError):
                        rpc.trigger(client,before_send=gate)
                    gate.assert_not_called()
                    self.assertNotIn("thread/start",self._opening_methods(client))

    def test_opening_revalidates_config_and_scoped_inventory_before_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            for mode in ("enabled", "new-disabled", "scoped-resource", "scoped-page", "scoped-outage"):
                with self.subTest(mode=mode):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    a=self._verified_opening_config()
                    b=self._verified_opening_config()
                    a["config"]["mcp_servers"]={"disabled":{"enabled":False}}
                    b["config"]["mcp_servers"]={"disabled":{"enabled":mode=="enabled"}}
                    if mode=="new-disabled":
                        b["config"]["mcp_servers"]["other"]={"enabled":False}
                    configs=iter((a,b))
                    replies["config/read"]=lambda *_: next(configs)
                    def inventory(params):
                        row=self._disabled_mcp("disabled")
                        cursor=None
                        if "threadId" in params:
                            if mode=="scoped-resource":
                                row["resources"]=[{"uri":"about:blank"}]
                            elif mode=="scoped-page":
                                cursor="offset-not-snapshot"
                            elif mode=="scoped-outage":
                                raise rpc.RpcError("private fatal string")
                        return {"data":[row],"nextCursor":cursor}
                    replies["mcpServerStatus/list"]=inventory
                    gate=mock.Mock()
                    with self.assertRaises((rpc.OpeningConfigError,rpc.OpeningInventoryError)) as exc:
                        rpc.trigger(client,before_send=gate)
                    self.assertNotIn("private",str(exc.exception))
                    methods=self._opening_methods(client)
                    self.assertEqual(methods.count("config/read"),2)
                    self.assertEqual(methods.count("thread/start"),1)
                    self.assertNotIn("turn/start",methods)
                    gate.assert_not_called()

    def test_disabled_enum_is_only_accepted_as_exact_string_in_thread_inventory(self):
        class PreSendVeto(Exception):
            pass
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            for override, scoped, allowed in (
                ({"runtimeStatus":"disabled"},True,True),
                ({"runtimeStatus":"disabled"},False,False),
                ({"runtimeStatus":"Disabled"},True,False),
                ({"runtimeStatus":{"type":"disabled"}},True,False),
                ({"runtimeStatus":"failed"},True,False),
                ({"runtimeStatus":"connected"},True,False),
                ({"runtimeStatus":"disabled","serverCapabilities":{}},True,False),
                ({"runtimeStatus":"disabled","name":"other"},True,False),
                ({"runtimeStatus":"disabled","environmentId":"fixture"},True,False),
            ):
                with self.subTest(override=override,scoped=scoped):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    replies["config/read"]["config"]["mcp_servers"]={"disabled":{"enabled":False}}
                    def status_inventory(params):
                        row=self._disabled_mcp("disabled")
                        if ("threadId" in params)==scoped:
                            row.update(override)
                        return {"data":[row],"nextCursor":None}
                    replies["mcpServerStatus/list"]=status_inventory
                    gate=mock.Mock(side_effect=PreSendVeto)
                    with self.assertRaises(PreSendVeto if allowed else rpc.OpeningInventoryError):
                        rpc.trigger(client,before_send=gate)
                    self.assertEqual(gate.call_count,int(allowed))
                    self.assertNotIn("turn/start",self._opening_methods(client))

    def test_opening_inventory_rejects_any_server_and_malformed_or_nonterminal_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            for pages in (
                [{"data":[{"name":"hidden","tools":{}}],"nextCursor":None}],
                [{"data":[{"tools":{"t":{}}}],"nextCursor":None}],
                [{"data":[],"nextCursor":17}],
                [{"data":[],"nextCursor":"valid-but-nonterminal"}],
                [{"data":[]}],
                [{"nextCursor":None}],
                [{"data":[],"nextCursor":None,"hasMore":True}],
                [{"data":[],"nextCursor":None,"tools":{"unknown":{}}}],
                [{"data":[],"nextCursor":"a"},{"data":[],"nextCursor":"a"}],
                [{"data":[],"nextCursor":str(i)} for i in range(12)],
                [rpc.RpcError("not supported")],
            ):
                with self.subTest(pages=pages):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    pending=iter(pages)
                    def inventory(*args):
                        page=next(pending)
                        if isinstance(page,Exception):
                            raise page
                        return page
                    replies["mcpServerStatus/list"]=inventory
                    with self.assertRaises(rpc.OpeningInventoryError):
                        rpc.trigger(client,before_send=lambda: None)
                    methods=self._opening_methods(client)
                    self.assertEqual(methods[0],"config/read")
                    self.assertEqual(set(methods[1:]),{"mcpServerStatus/list"})

    def test_opening_fails_when_account_or_quota_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            bad = (
                ("account/read",{"account":{"type":"apiKey"},"userId":"fixture"}),
                ("account/read",{"account":{"type":"chatgpt"}}),
                ("account/read",{"account":None,"userId":"fixture"}),
                ("account/rateLimits/read",{"rateLimitsByLimitId":{"codex":{}}}),
                ("account/rateLimits/read",self._verified_opening_usage()|{"ordinaryUsageAllowed":False}),
                ("account/rateLimits/read",self._verified_opening_usage()|{"ordinaryUsageAllowed":None}),
                ("account/rateLimits/read",self._verified_opening_usage()|{"rateLimitsByLimitId":{"other":{}}}),
                ("account/rateLimits/read",self._verified_opening_usage()|{"rateLimitsByLimitId":{"codex":{"limitId":"other"}}}),
            )
            for method, response in bad:
                with self.subTest(method=method,response=response):
                    client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
                    replies[method]=response
                    with self.assertRaises(rpc.OpeningAccountError):
                        rpc.trigger(client,before_send=lambda: None)
                    self.assertNotIn("model/list",self._opening_methods(client))
                    self.assertNotIn("thread/start",self._opening_methods(client))
                    self.assertNotIn("turn/start",self._opening_methods(client))

    def test_gate_is_required_and_can_block_send(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            client,_=self._opening_fixture(cwd,self._verified_opening_response(cwd))
            with self.assertRaises(rpc.OpeningAdmissionError):
                rpc.trigger(client)
            client.call.assert_not_called()
            def reject():
                raise RuntimeError("window active")
            with self.assertRaisesRegex(RuntimeError,"window active"):
                rpc.trigger(client,before_send=reject)
            self.assertNotIn("turn/start",self._opening_methods(client))

    def test_workspace_changes_abort_and_unknown_send_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as directory:
            cwd=Path(directory).resolve()
            client,replies=self._opening_fixture(cwd,self._verified_opening_response(cwd))
            def changed():
                (cwd/"unexpected").touch()
            with self.assertRaises(rpc.OpeningWorkspaceError):
                rpc.trigger(client,before_send=changed)
            self.assertNotIn("turn/start",self._opening_methods(client))
            (cwd/"unexpected").unlink()
            replies["turn/start"]=rpc.TransportError("fixture timeout")
            with self.assertRaises(rpc.TransportError):
                rpc.trigger(client,before_send=lambda: None)
            with self.assertRaises(rpc.OpeningAdmissionError):
                rpc.trigger(client,before_send=lambda: None)
            self.assertEqual(self._opening_methods(client).count("turn/start"),1)

    def test_trigger_starts_minimal_turn_without_waiting(self):
        class FakeRpc(rpc.Rpc):
            isolated = True
            opening = True

            def __init__(self, cwd):
                self.cwd = cwd
                self.calls = []

            def call(self, method, params=None, timeout=30):
                self.calls.append((method, params, timeout))
                if method == "config/read":
                    return RpcTests._verified_opening_config()
                if method == "mcpServerStatus/list":
                    return {"data": [], "nextCursor": None}
                if method == "account/read":
                    return RpcTests._verified_opening_identity()
                if method == "account/rateLimits/read":
                    return RpcTests._verified_opening_usage()
                if method == "model/list":
                    return {
                        "data": [
                            {
                                "id": "gpt-5-codex-mini",
                                "model": "gpt-5-codex-mini",
                                "displayName": "Codex mini",
                                "hidden": False,
                                "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                            }
                        ]
                    }
                if method == "thread/start":
                    self.thread_params = params
                    return RpcTests._verified_opening_response(self.cwd)
                if method == "turn/start":
                    self.turn_params = params
                    return {"turn": {"id": "turn-456"}}
                raise AssertionError(method)

        with tempfile.TemporaryDirectory() as directory:
            client = FakeRpc(Path(directory).resolve())
            gate = mock.Mock()
            self.assertEqual(rpc.trigger(client, before_send=gate), {"thread_id": "thread-123", "turn_id": "turn-456"})
            gate.assert_called_once_with()
            self.assertEqual([item[0] for item in client.calls],
                             _OPENING_SAFE_PREFLIGHT+["model/list","thread/start","config/read","mcpServerStatus/list","turn/start"])
            self.assertEqual(client.calls[0][1], {"cwd":str(Path(directory).resolve()),"includeLayers":False})
            self.assertEqual(client.calls[1][1], {"limit":50,"detail":"full"})
            self.assertEqual(client.calls[2][1], {"refreshToken":False})
            self.assertEqual(client.calls[3][1], {"excludeResetCreditDetails":True})
            self.assertEqual(client.calls[4][1]["modelProvider"], "openai")
            self.assertEqual(client.thread_params["sandbox"], "read-only")
            self.assertEqual(client.thread_params["approvalPolicy"], "never")
            self.assertIs(client.thread_params["allowProviderModelFallback"], False)
            self.assertEqual(client.thread_params["environments"], [])
            self.assertEqual(client.thread_params["dynamicTools"], [])
            self.assertTrue(client.thread_params["ephemeral"])
            self.assertNotIn("baseInstructions", client.thread_params)
            self.assertNotIn("developerInstructions", client.thread_params)
            self.assertNotIn("config", client.thread_params)
            self.assertEqual(client.calls[-2][1], {"limit":50,"detail":"full","threadId":"thread-123"})
            self.assertEqual(client.turn_params["input"], [{"type": "text", "text": "Reply only with OK. Do not use tools."}])
            self.assertEqual(client.pulse_model, "gpt-5-codex-mini")
            self.assertEqual(client.pulse_effort, "low")
            self.assertEqual(client.turn_params["effort"], client.pulse_effort)

    @staticmethod
    def _usage_notice(total, last=None, thread="ephemeral-thread", turn="pulse-turn"):
        return {"method": "thread/tokenUsage/updated", "params": {
            "threadId": thread, "turnId": turn,
            "tokenUsage": {"total": total, "last": last},
        }}

    def test_usage_returns_cumulative_snapshot_and_waits_for_late_events(self):
        client = rpc.Rpc().for_scheduler()
        client._notice(self._usage_notice({"totalTokens": 100, "inputTokens": 90}))
        final = {"totalTokens": 150, "inputTokens": 135, "cachedInputTokens": 0,
                 "outputTokens": 15, "reasoningOutputTokens": 5}
        sender = threading.Timer(0.025, lambda: client._notice(
            self._usage_notice(final, {"totalTokens": 50, "inputTokens": 45})))
        sender.start()
        try:
            result = client.wait_token_usage("ephemeral-thread", "pulse-turn", timeout=1, quiet=0.15)
            self.assertEqual(result, {"total": 150, "input": 135, "cached": 0,
                                      "output": 15, "reasoning": 5})
            result["total"] = 999
            self.assertEqual(client.wait_token_total("ephemeral-thread", "pulse-turn", timeout=0), 150)
            self.assertEqual(client.wait_token_usage("ephemeral-thread", "pulse-turn", timeout=0)["total"], 150)
        finally:
            sender.join(timeout=1)

    def test_usage_missing_fields_are_unknown_and_scoped(self):
        client = rpc.Rpc().for_scheduler()
        unknown = dict.fromkeys(("total", "input", "cached", "output", "reasoning"))
        client._notice(self._usage_notice({"totalTokens": 10, "inputTokens": True,
                                         "cachedInputTokens": -1, "outputTokens": 0},
                                        {"inputTokens": 999, "reasoningOutputTokens": 999}))
        client._notice(self._usage_notice({"totalTokens": 500}, thread="other-thread"))
        self.assertEqual(client.wait_token_usage("ephemeral-thread", "pulse-turn", timeout=0),
                         dict(unknown, total=10, output=0))
        self.assertEqual(client.wait_token_usage("ephemeral-thread", "other-turn", timeout=0), unknown)
        client._notice(self._usage_notice(None, {"totalTokens": 20}, turn="last-only"))
        self.assertEqual(client.wait_token_usage("ephemeral-thread", "last-only", timeout=0), unknown)
        self.assertIsNone(client.wait_token_total("ephemeral-thread", "last-only", timeout=0))

    def test_non_scheduler_usage_notification_stays_in_event_queue(self):
        client = rpc.Rpc()
        notice = self._usage_notice({"totalTokens": 10})
        client._notice(notice)
        self.assertEqual(client.next_event(timeout=0), notice)

    def test_trigger_refuses_nonisolated_or_nonempty_workspace(self):
        class FakeRpc(rpc.Rpc):
            isolated = True
            opening = True
            cwd = None

        with self.assertRaises(rpc.RpcError):
            rpc.trigger(FakeRpc())
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "not-empty.txt").write_text("x", encoding="utf-8")
            client = FakeRpc()
            client.cwd = Path(directory)
            with self.assertRaises(rpc.RpcError):
                rpc.trigger(client, before_send=lambda: None)


if __name__ == "__main__":
    unittest.main()
