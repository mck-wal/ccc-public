import unittest

from ccc.send_note import describe
from ccc.task_display import resume_explanation


class ResumePermissionReasonTests(unittest.TestCase):
    CASES = {
        "Saved sandbox policy is invalid": "保存的沙箱权限记录无效",
        "Permission state is incomplete": "权限状态信息不完整",
        "Managed file-system policy is unknown": "文件系统权限策略无法识别",
        "Unknown filesystem entry": "文件系统权限条目无法识别",
        "Managed write permissions cannot be confirmed": "可写目录范围无法确认",
        "Saved sandbox policy is unknown": "原沙箱权限策略无法识别",
        "Resumed sandbox permissions do not match the saved policy": "恢复后的沙箱权限与原记录不同",
        "Network policy changed or could not be confirmed": "网络权限与原记录不同或无法确认",
        "Missing write location": "原可写目录记录缺失",
        "Unknown write location": "可写目录类型无法识别",
        "Unsupported special write location": "临时目录授权类型不受支持",
        "Temporary write scope changed": "临时目录授权范围发生变化",
        "Missing write permissions": "可写目录权限记录缺失",
        "Working directory was not writable": "当前工作目录超出原可写范围",
        "Write locations changed": "可写目录范围发生变化",
        "Saved approval policy is invalid": "保存的审批策略记录无效",
        "Resumed approval policy does not match the saved policy": "审批策略与原记录不同",
        "Codex did not confirm the resumed thread identity": "返回的会话标识与目标不一致",
        "Codex omitted part of the thread permission/configuration snapshot": "权限或配置快照缺少必要字段",
        "Codex returned an unknown or incomplete sandbox policy": "沙箱权限快照缺失或无法识别",
        "Codex returned an unknown approval policy": "审批策略快照无法识别",
        "Codex returned an incomplete granular approval policy": "细粒度审批策略快照缺少字段",
        "Codex did not confirm the approval policy": "未能确认审批策略",
        "Codex returned an unknown approval reviewer": "审批人信息无法识别",
        "Codex did not report the active permission profile": "活动权限配置档案缺失",
        "Codex returned an invalid active permission profile": "活动权限配置档案无效",
        "会话不属于当前账户或缺少权限记录": "会话账户与当前账户不符，或原权限记录缺失",
        "采样期间账户已变更": "核验期间账户发生变化",
        "账户已变更": "当前账户与任务记录不符",
        "任务账户不符": "任务绑定账户与当前账户不一致",
    }

    def test_all_known_fixed_permission_errors_are_classified(self):
        for internal, public in self.CASES.items():
            with self.subTest(internal=internal):
                note = describe("resuming", PermissionError(internal))
                self.assertEqual(note, f"原会话校验失败（{public}），正文未发送。")
                self.assertNotIn(internal, note)

    def test_unknown_permission_error_is_conservative_and_redacted(self):
        secret = "C:/private/session-123/prompt-body-secret"
        note = describe("resuming", PermissionError(secret))
        self.assertEqual(
            note,
            "原会话校验失败（权限原因无法安全识别，请核对当前账户与审批状态），正文未发送。",
        )
        self.assertNotIn(secret, note)
        self.assertNotIn("session-123", note)
        self.assertNotIn("prompt-body-secret", note)

    def test_new_resume_notes_do_not_trigger_legacy_task_detail(self):
        note = describe(
            "resuming",
            PermissionError("Resumed approval policy does not match the saved policy"),
        )
        self.assertFalse(note.startswith("原会话校验失败，正文未发送。"))
        self.assertEqual(resume_explanation(note), "")

    def test_unknown_resume_exception_is_redacted_and_avoids_legacy_prefix(self):
        note = describe("resuming", RuntimeError("private path and prompt contents"))
        self.assertEqual(
            note,
            "原会话校验失败（原因无法安全识别，请核对当前会话状态），正文未发送。",
        )
        self.assertNotIn("private path", note)
        self.assertEqual(resume_explanation(note), "")

    def test_known_account_mismatch_is_specific_before_resume_phase(self):
        self.assertEqual(
            describe("preflight", PermissionError("账户已变更")),
            "提交前检查失败，正文未发送。当前账户与任务记录不符。",
        )

    def test_unknown_permission_error_in_other_phases_keeps_generic_message(self):
        self.assertEqual(
            describe("preflight", PermissionError("private detail")),
            "提交前检查失败，正文未发送。请核对账户或审批权限。",
        )


if __name__ == "__main__":
    unittest.main()
