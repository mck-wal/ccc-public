import ast
import unittest
from pathlib import Path

from ccc.task_display import resume_explanation, task_columns, task_state_label


class TaskDisplayTests(unittest.TestCase):
    def test_columns_keep_name_model_and_note_visible_at_minimum_widths(self):
        columns = task_columns()
        values = {row[0]: row for row in columns}
        self.assertGreaterEqual(values["title"][3], 170)
        self.assertGreaterEqual(values["model"][3], 138)
        self.assertGreaterEqual(values["note"][3], 190)
        self.assertTrue(values["title"][4])
        self.assertTrue(values["model"][4])
        self.assertTrue(values["note"][4])
        self.assertEqual(task_columns(1.5)[3][2:4], (330, 255))

    def test_external_handoff_label_does_not_misrepresent_other_states(self):
        note = "原会话已由外部接手，检测到本人继续"
        self.assertEqual(task_state_label("stop", note), "原会话已接手")
        self.assertEqual(task_state_label("running", note), "执行中")
        self.assertEqual(task_state_label("stop", "未发送。"+note), "已停止")
        self.assertEqual(task_state_label("stop", None), "已停止")

    def test_explicit_writer_occupancy_has_safe_action_guidance(self):
        text = resume_explanation("续接阶段 · 原会话正由另一写者占用，尚未发送正文。")
        self.assertIn("明确的写入占用", text)
        self.assertIn("无需重新排队", text)

    def test_legacy_task_one_note_stays_environment_independent(self):
        import inspect
        note = "原会话校验失败，正文未发送。请核对当前状态后再继续。"
        text = resume_explanation(note)
        self.assertEqual(tuple(inspect.signature(resume_explanation).parameters), ("note",))
        self.assertEqual(text, resume_explanation(note))
        self.assertTrue(text.startswith("提交前校验未通过，未发送。旧版未记录具体原因。"))
        self.assertIn("如已手动继续，无需重新排队。", text)
        self.assertNotIn("占用", text)

    def test_ui_explanation_uses_only_the_stored_note(self):
        ui_path = Path(__file__).parents[1] / "ccc" / "ui.py"
        tree = ast.parse(ui_path.read_text(encoding="utf-8"))
        calls = [node for node in ast.walk(tree)
                 if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name)
                 and node.func.id == "resume_explanation"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0].args), 1)
        self.assertEqual(calls[0].keywords, [])
        self.assertEqual(ast.dump(calls[0].args[0]),
                         ast.dump(ast.parse("row['note']", mode="eval").body))

    def test_empty_notes_are_not_interpreted(self):
        self.assertEqual(resume_explanation(None), "")
        self.assertEqual(resume_explanation(""), "")

    def test_unknown_note_is_not_interpreted(self):
        self.assertEqual(resume_explanation("其他失败原因"), "")


if __name__ == "__main__":
    unittest.main()

