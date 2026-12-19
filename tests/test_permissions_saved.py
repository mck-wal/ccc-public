import unittest

import json

from ccc.guard import permission_fingerprint, verify, workspace_resume_params


class SavedPermissionTests(unittest.TestCase):
    def test_disabled_policy_preserves_full_access_and_approval(self):
        resumed = {"sandbox": {"type": "dangerFullAccess"}, "approvalPolicy": "never"}
        self.assertTrue(verify({"type": "disabled"}, "never", resumed))

    def test_changed_approval_is_rejected(self):
        resumed = {"sandbox": {"type": "dangerFullAccess"}, "approvalPolicy": "on-request"}
        with self.assertRaises(PermissionError):
            verify({"type": "disabled"}, "never", resumed)

    def test_unmatched_sandbox_is_rejected(self):
        resumed = {"sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}
        with self.assertRaises(PermissionError):
            verify({"type": "disabled"}, "never", resumed)

    def test_unknown_saved_policy_is_rejected(self):
        resumed = {"sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}
        with self.assertRaises(PermissionError):
            verify({"type": "future-policy"}, "never", resumed)

    def test_managed_read_only_restricted_network_is_accepted(self):
        saved = {"type": "managed", "file_system": {"type": "restricted", "entries": [{"access": "read", "path": {"type":"special", "value":{"kind":"root"}}}]}, "network": "restricted"}
        resumed = {"sandbox": {"type": "readOnly", "networkAccess": False}, "approvalPolicy": "never"}
        self.assertTrue(verify(saved, "never", resumed))

    def test_restricted_network_rejects_true_missing_or_non_boolean_access(self):
        saved = {"type": "managed", "file_system": {"type": "restricted", "entries": [{"access": "read", "path": {"type":"special", "value":{"kind":"root"}}}]}, "network": "restricted"}
        invalid_sandboxes = (
            {"type": "readOnly", "networkAccess": True},
            {"type": "readOnly"},
            {"type": "readOnly", "networkAccess": 0},
            {"type": "readOnly", "networkAccess": "false"},
        )
        for sandbox in invalid_sandboxes:
            with self.subTest(sandbox=sandbox):
                resumed = {"sandbox": sandbox, "approvalPolicy": "never"}
                with self.assertRaises(PermissionError):
                    verify(saved, "never", resumed)

    def test_fingerprint_is_canonical_and_preserves_rule_order(self):
        approval = {"granular": {"sandbox_approval":True, "rules":False, "mcp_elicitations":True}}
        entries = [
            {"access":"read", "path":{"type":"special","value":{"kind":"root"}}},
            {"access":"write", "path":{"type":"path","path":r"C:\p"}},
        ]
        permissions = {"network":"restricted", "type":"managed",
                       "file_system":{"entries":entries, "type":"restricted"}}
        a = permission_fingerprint(permissions, approval)
        b = permission_fingerprint(json.dumps(permissions, indent=2, sort_keys=True), json.dumps(approval))
        self.assertRegex(a, r"^[0-9a-f]{64}$")
        self.assertEqual(a,b)
        entries.reverse()
        self.assertNotEqual(a,permission_fingerprint(permissions,approval))

    def test_fingerprint_rejects_malformed_saved_policy_or_approval(self):
        for saved, approval in [
            ('{"type":"disabled","type":"managed"}', 'never'),
            ({"type":"managed","network":"restricted"}, "never"),
            ('{"type":"disabled","extra":NaN}', 'never'),
            ('{"type":"disabled"}', "anything"),
            ('{"type":"disabled"}', '{"granular":{"rules":true,"rules":false}}'),
        ]:
            with self.subTest(saved=saved, approval=approval):
                with self.assertRaises(PermissionError):
                    permission_fingerprint(saved, approval)

    def test_projection_does_not_replace_arbitrary_read_carveout(self):
        cwd = r"C:\work"
        entries=[
            {"access":"read","path":{"type":"special","value":{"kind":"root"}}},
            {"access":"write","path":{"type":"path","path":cwd}},
            {"access":"read","path":{"type":"path","path":cwd+r"\private"}},
            {"access":"write","path":{"type":"special","value":{"kind":"tmpdir"}}},
            {"access":"write","path":{"type":"special","value":{"kind":"slash_tmp"}}},
        ]
        saved={"type":"managed","file_system":{"type":"restricted","entries":entries},"network":"restricted"}
        same_legacy={"type":"workspaceWrite","writableRoots":[],"networkAccess":False,
                     "excludeSlashTmp":False,"excludeTmpdirEnvVar":False}
        with self.assertRaisesRegex(PermissionError,"read restrictions"):
            workspace_resume_params((saved,"on-request"),cwd)
        with self.assertRaisesRegex(PermissionError,"read restrictions"):
            verify(saved,"on-request",{"cwd":cwd,"sandbox":same_legacy,"approvalPolicy":"on-request"})

    def test_projection_does_not_drop_denials_even_if_resumed_mode_matches(self):
        entries=[
            {"access":"read","path":{"type":"special","value":{"kind":"root"}}},
            {"access":"deny","path":{"type":"path","path":r"C:\protected"}},
        ]
        saved={"type":"managed","file_system":{"type":"restricted","entries":entries},"network":"restricted"}
        with self.assertRaisesRegex(PermissionError,"denies"):
            verify(saved,"never",{"sandbox":{"type":"readOnly","networkAccess":False},"approvalPolicy":"never"})

    def test_rejects_legacy_runtime_roots_outside_saved_scope(self):
        cwd=r"C:\work"
        entries=[
            {"access":"read","path":{"type":"special","value":{"kind":"root"}}},
            {"access":"write","path":{"type":"path","path":cwd}},
        ]
        saved={"type":"managed","file_system":{"type":"restricted","entries":entries},"network":"restricted"}
        actual={"type":"workspaceWrite","networkAccess":False,"writableRoots":[],
                "excludeSlashTmp":True,"excludeTmpdirEnvVar":True}
        base={"cwd":cwd,"sandbox":actual,"approvalPolicy":"never"}
        self.assertTrue(verify(saved,"never",{**base,"runtimeWorkspaceRoots":[cwd]}))
        with self.assertRaisesRegex(PermissionError,"Runtime workspace roots"):
            verify(saved,"never",{**base,"runtimeWorkspaceRoots":[cwd,r"D:\private"]})



if __name__ == "__main__":
    unittest.main()
