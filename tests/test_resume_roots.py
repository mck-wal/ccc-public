import json
import unittest
from unittest.mock import patch
from pathlib import PureWindowsPath

import ccc.sessions as sessions
from ccc.guard import workspace_resume_params


class WorkspaceResumeParamsTests(unittest.TestCase):
    def setUp(self):
        self.base = PureWindowsPath(r"C:\Codex")
        self.cwd = self.base / "2026-12-15" / "main"
        self.read_only = self.cwd / ".git"
        self.write_roots = [self.cwd, self.base, PureWindowsPath(r"D:\another-project")]

    @staticmethod
    def path_entry(access, path):
        return {"access": access, "path": {"type": "path", "path": str(path)}}

    @staticmethod
    def special_entry(access, kind):
        return {"access": access, "path": {"type": "special", "value": {"kind": kind}}}

    def valid_entries(self):
        return [
            self.special_entry("read", "root"),
            *(self.path_entry("write", path) for path in self.write_roots),
            *({**self.path_entry("read", path / key), "missing_path_behavior": "skip"}
              for path in self.write_roots for key in [".git",".agents",".codex",".aws"]),
            self.special_entry("write", "slash_tmp"),
            self.special_entry("write", "tmpdir"),
        ]

    @staticmethod
    def saved_permissions(entries):
        saved_policy = {
            "type": "managed",
            "network": "restricted",
            "file_system": {"type": "restricted", "entries": entries},
        }
        # Watch.permissions() returns the sqlite fetchone() pair unchanged.
        return (json.dumps(saved_policy), "on-request")

    def test_read_only_root_and_paths_are_not_added_to_write_roots(self):
        result = workspace_resume_params(
            self.saved_permissions(self.valid_entries()), str(self.cwd)
        )
        self.assertEqual(
            result,
            {
                "sandbox": "workspace-write",
                "runtimeWorkspaceRoots": [str(path) for path in self.write_roots],
            },
        )

    def test_watch_permissions_tuple_is_accepted(self):
        saved = self.saved_permissions(self.valid_entries())
        self.assertIsInstance(saved, tuple)
        self.assertEqual(len(saved), 2)
        self.assertIsNotNone(workspace_resume_params(saved, str(self.cwd)))

    def test_write_root_special_is_rejected(self):
        entries = self.valid_entries()
        entries[0] = self.special_entry("write", "root")
        with self.assertRaises(PermissionError):
            workspace_resume_params(self.saved_permissions(entries), str(self.cwd))

    def test_unknown_special_is_rejected(self):
        entries = self.valid_entries()
        entries.append(self.special_entry("read", "unknown"))
        with self.assertRaises(PermissionError):
            workspace_resume_params(self.saved_permissions(entries), str(self.cwd))

    def test_deny_entry_is_rejected_instead_of_dropping_its_restriction(self):
        entries = self.valid_entries()
        entries.append(self.path_entry("none", self.base / "denied"))
        with self.assertRaises(PermissionError):
            workspace_resume_params(self.saved_permissions(entries), str(self.cwd))

    def test_cwd_must_be_one_of_the_saved_write_roots(self):
        outside = self.base / "outside"
        with self.assertRaisesRegex(PermissionError, "not writable"):
            workspace_resume_params(self.saved_permissions(self.valid_entries()), str(outside))

    def test_resume_passes_watch_permissions_roots_to_thread_resume(self):
        saved = self.saved_permissions(self.valid_entries())
        rpc = type("FakeRPC", (), {})()
        rpc.saved_permissions = saved
        rpc.network_turn = None
        snapshot = {"turn_id": "turn-1", "status": "quota", "cwd": str(self.cwd)}
        resumed = {"threadId": "thread-1"}
        expected_params = {
            "threadId": "thread-1",
            "excludeTurns": True,
            "sandbox": "workspace-write",
            "runtimeWorkspaceRoots": [str(path) for path in self.write_roots],
        }
        with (
            patch.object(sessions, "inspect_thread", side_effect=[snapshot, snapshot]),
            patch.object(sessions, "_assert_thread_config"),
            patch.object(sessions, "_call", return_value=resumed) as call,
            patch.object(sessions, "_permission_snapshot"),
            patch.object(sessions, "_assert_resumed_config"),
            patch.object(sessions, "_start_turn", return_value="started"),
            patch("ccc.guard.verify") as verify,
        ):
            result = sessions.resume(rpc, "thread-1", "turn-1", "continue", "model", "high", str(self.cwd))
        self.assertEqual(result, "started")
        call.assert_called_once_with(rpc, "thread/resume", expected_params)
        verify.assert_called_once_with(*saved, resumed)

    def test_production_shape_checks_original_and_returned_permissions_before_send(self):
        from tests.test_sessions import CWD, EFFORT, MODEL, THREAD_ID, TURN_ID, ResumeTests, resumed
        restore_cwd = PureWindowsPath(CWD)
        self.cwd = restore_cwd
        self.write_roots = [restore_cwd, restore_cwd.parent, PureWindowsPath(r"D:\other-root")]
        saved = self.saved_permissions(self.valid_entries())
        exact = {
            **resumed(sandbox_type="workspaceWrite"),
            "approvalPolicy": "on-request",
            "sandbox": {
                "type": "workspaceWrite",
                "networkAccess": False,
                "writableRoots": [str(k) for k in self.write_roots[1:]],
                "excludeSlashTmp": False,
                "excludeTmpdirEnvVar": False,
            },
            "activePermissionProfile": {"id": ":workspace", "extends": None},
            "runtimeWorkspaceRoots": [str(k) for k in self.write_roots],
        }
        rpc = ResumeTests().make_rpc(resumed_reply=exact)
        rpc.saved_permissions = saved
        result = sessions.resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        self.assertEqual(result["thread_id"], THREAD_ID)
        sent = [param for method, param in rpc.calls if method == "turn/start"]
        self.assertEqual(len(sent), 1)
        self.assertNotIn("sandboxPolicy", sent[0])
        self.assertNotIn("approvalPolicy", sent[0])
        self.assertNotIn("approvalsReviewer", sent[0])

        for invalid in (
            {**exact, "sandbox": {"type": "readOnly", "networkAccess": False}},
            {**exact, "approvalPolicy": "never"},
            {**exact, "runtimeWorkspaceRoots": [CWD, r"D:\ungranted"]},
            {**exact, "sandbox": {**exact["sandbox"], "networkAccess": True}},
        ):
            rpc = ResumeTests().make_rpc(resumed_reply=invalid)
            rpc.saved_permissions = saved
            with self.subTest(invalid=invalid):
                with self.assertRaises(PermissionError):
                    sessions.resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
                self.assertNotIn("turn/start", [method for method, _ in rpc.calls])

    def test_unsupported_saved_permission_never_reaches_resume(self):
        from tests.test_sessions import CWD, EFFORT, MODEL, THREAD_ID, TURN_ID, ResumeTests
        rpc = ResumeTests().make_rpc()
        self.cwd = PureWindowsPath(CWD)
        self.write_roots = [self.cwd, self.cwd.parent, PureWindowsPath(r"D:\other-root")]
        rules = self.valid_entries() + [self.path_entry("read", self.cwd / "sensitive")]
        rpc.saved_permissions = self.saved_permissions(rules)
        with self.assertRaisesRegex(PermissionError, "read restrictions"):
            sessions.resume(rpc, THREAD_ID, TURN_ID, "continue", MODEL, EFFORT, CWD)
        calls = [method for method, _ in rpc.calls]
        self.assertNotIn("thread/resume", calls)
        self.assertNotIn("turn/start", calls)

    def test_keeps_persistent_read_carveout_even_under_builtin_name(self):
        entries = self.valid_entries()
        read = next(entry for entry in entries if entry.get("missing_path_behavior") == "skip")
        read.pop("missing_path_behavior")
        with self.assertRaisesRegex(PermissionError, "read restrictions"):
            workspace_resume_params(self.saved_permissions(entries), str(self.cwd))

    def test_both_temporary_special_roots_are_required(self):
        entries = [entry for entry in self.valid_entries() if not (
            entry["path"].get("type") == "special"
            and entry["path"].get("value", {}).get("kind") == "tmpdir"
        )]
        self.assertIsNone(workspace_resume_params(self.saved_permissions(entries), str(self.cwd)))


if __name__ == "__main__":
    unittest.main()
