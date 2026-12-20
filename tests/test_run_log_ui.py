from unittest import TestCase
import tkinter as tk

from ccc.run_log_ui import RunLog, grouped_events, log_level, _offset_for


class RunLogTests(TestCase):
    def test_repeats_only_fold_when_equal_adjacent_and_close_in_time(self):
        groups=grouped_events([(700,"发送失败"),(650,"发送失败"),(640,"已保存"),
                               (630,"发送失败"), (200,"发送失败")])
        self.assertEqual([x.count for x in groups],[2,1,1,1])
        self.assertEqual(groups[0].oldest,650)
        self.assertEqual(groups[0].latest,700)
        self.assertEqual(groups[0].level,"error")
        self.assertEqual(groups[1].level,"success")
        self.assertIn("×2",groups[0].text())

    def test_offline_not_an_error_and_negation_does_not_hide_real_errors(self):
        self.assertEqual(log_level("Codex 已关闭 · 等待重新打开"),"info")
        self.assertEqual(log_level("未发生错误，已保存"),"success")
        self.assertEqual(log_level("失败，需核对"),"error")

    def test_anchor_survives_log_arrival_and_growing_group(self):
        old=grouped_events([(90,"失败\n再试"),(80,"已保存")])
        updated=grouped_events([(95,"失败\n再试"),(90,"失败\n再试"),(80,"已保存")])
        self.assertEqual(_offset_for(old,updated,2),2)
        added=grouped_events([(100,"已完成"),(95,"失败\n再试"),(90,"失败\n再试"),(80,"已保存")])
        self.assertEqual(_offset_for(old,added,2),3)

    def test_native_filter_and_closed_state_without_altering_history(self):
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.geometry("800x450")
        log=RunLog(root)
        events=[(100,"重复失败"),(97,"重复失败"),(85,"已完成")]
        log.render(events,"closed")
        root.update_idletasks()
        self.assertIn("Codex 已关闭",log.context.cget("text"))
        self.assertIn("×2",log.view.get("1.0","end-1c"))
        self.assertEqual(len(log.visible),2)
        log.buttons["error"].invoke()
        self.assertIn("重复失败",log.view.get("1.0","end-1c"))
        self.assertNotIn("已完成",log.view.get("1.0","end-1c"))
        log.buttons["warning"].invoke()
        self.assertIn("没有符合",log.view.get("1.0","end-1c"))
        log.render(events,"open")
        self.assertNotIn("Codex 已关闭",log.context.cget("text"))
        self.assertEqual(tuple(events),log.events)
