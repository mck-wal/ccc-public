import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ccc.detect import Watch
from ccc.store import Store


class TaskRemovalSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "tasks.sqlite"
        self.store = Store(self.db_path)
        self.store.set(account="acct", recovery=True)
        self.since = int(self.store.get("since"))

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def add(self, thread="thread", turn="old", account="acct"):
        return self.store.add("Resume task", "", str(self.root), "gpt-6.2-sol", "high",
                              thread_id=thread, turn_id=turn, account=account)

    def detected_resume(self):
        home = self.root / "codex"
        sessions = home / "sessions"
        sessions.mkdir(parents=True)
        rollout = sessions / "rollout-thread.jsonl"
        event = {"type": "event_msg", "payload": {"type": "task_complete",
                 "completed_at": self.since + 10, "turn_id": "old",
                 "error": {"codex_error_info": "usage_limit_exceeded"}}}
        rollout.write_text(json.dumps(event) + "\n", encoding="utf-8")
        with closing(sqlite3.connect(home / "state_5.sqlite")) as conn:
            conn.execute("""create table threads(id,rollout_path,cwd,model,reasoning_effort,
                updated_at_ms,name,archived,source,model_provider,creator_account_id,updated_at,thread_source)""")
            conn.execute("insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         ("thread", str(rollout), str(self.root), "gpt-6.2-sol", "high",
                          (self.since + 10) * 1000, "Auto detected", 0, "vscode", "openai", "owner",
                          self.since + 10, "user"))
            conn.commit()
        Watch(home).scan(self.store, "owner", "acct")
        rows = self.store.jobs()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["state"], rows[0]["thread_id"]),
                         ("resume", "wait", "thread"))
        jid = rows[0]["id"]
        self.assertTrue(self.store.change(jid, "wait", state="check",
                                          note="原会话校验失败，正文未发送"))
        return jid, home

    def test_detected_check_removal_survives_reopen_without_reimport(self):
        jid, home = self.detected_resume()
        source = self.store.db.execute("select source from jobs where id=?", (jid,)).fetchone()[0]
        self.assertTrue(self.store.remove_task(jid))
        history = self.store.timeline(jid)
        self.assertGreaterEqual(len(history), 2)
        self.assertEqual(self.store.db.execute(
            "select source from jobs where id=?", (jid,)).fetchone()[0], source)
        self.store.close()
        self.store = Store(self.db_path)
        Watch(home).scan(self.store, "owner", "acct")
        self.assertEqual(self.store.jobs(), [])
        self.assertEqual(self.store.db.execute(
            "select state,hidden_at,source from jobs where id=?", (jid,)
        ).fetchone()["state"], "cancel")
        self.assertEqual(self.store.db.execute(
            "select count(*) from jobs where source=?", (source,)
        ).fetchone()[0], 1)

    def test_active_or_possibly_submitted_jobs_cannot_be_cancelled_or_removed(self):
        jid = self.add("active")
        self.assertTrue(self.store.change(jid, "wait", state="sending"))
        self.assertFalse(self.store.action(jid, "cancel"))
        self.assertFalse(self.store.remove_task(jid))

        jid = self.add("pending")
        self.assertTrue(self.store.change(jid, "wait", state="sending"))
        self.store.prepare_receipt(jid, "pending", "old", "prompt")
        self.assertTrue(self.store.change(jid, "sending", state="check"))
        self.assertFalse(self.store.action(jid, "cancel"))
        self.assertFalse(self.store.remove_task(jid))

        jid = self.add("sent")
        self.assertTrue(self.store.change(jid, "wait", state="check", sent="prompt"))
        self.assertFalse(self.store.action(jid, "cancel"))
        self.assertFalse(self.store.remove_task(jid))

    def test_account_and_dependencies_on_either_side_block_removal(self):
        jid = self.add("foreign", account="other")
        self.assertFalse(self.store.remove_task(jid))
        self.assertTrue(self.store.change(jid, "wait", state="check"))
        self.assertFalse(self.store.action(jid, "cancel"))
        self.assertFalse(self.store.remove_task(jid))

        for relation in ("dependencies", "step_review"):
            for edge in ("child", "parent"):
                jid = self.add(relation + edge)
                self.assertTrue(self.store.change(jid, "wait", state="check"))
                other = self.add(relation + edge + "-other")
                child, parent = (jid, other) if edge == "child" else (other, jid)
                self.store.db.execute(f"insert into {relation}(child,parent) values(?,?)",
                                      (child, parent))
                self.assertFalse(self.store.remove_task(jid), (relation, edge))

    def test_cancel_then_remove_legacy_resume_does_not_reimport_or_lose_history(self):
        jid, home = self.detected_resume()
        self.assertTrue(self.store.action(jid, "cancel"))
        self.store.db.execute("update jobs set submission='legacy' where id=?", (jid,))
        self.store.db.commit()
        before = self.store.db.execute(
            "select source,submission,state from jobs where id=?", (jid,)
        ).fetchone()
        self.assertTrue(self.store.remove_task(jid))
        self.assertFalse(self.store.remove_task(jid))
        self.assertGreaterEqual(len(self.store.timeline(jid)), 2)
        self.store.close()
        self.store = Store(self.db_path)
        Watch(home).scan(self.store, "owner", "acct")
        self.assertEqual(self.store.jobs(), [])
        after = self.store.db.execute(
            "select source,submission,state,hidden_at from jobs where id=?", (jid,)
        ).fetchone()
        self.assertEqual(tuple(after)[:3], tuple(before))
        self.assertGreater(after["hidden_at"], 0)

    def test_cancelled_removal_still_checks_account_receipts_and_dependencies(self):
        for thread, field, value in (("attempted-cancel", "attempts", 1),
                                     ("sent-cancel", "sent", "prompt"),
                                     ("unknown-cancel", "submission", "unknown")):
            jid = self.add(thread)
            self.assertTrue(self.store.action(jid, "cancel"))
            self.store.db.execute(f"update jobs set {field}=? where id=?", (value, jid))
            self.store.db.commit()
            self.assertFalse(self.store.remove_task(jid), thread)
        jid = self.add("pending-cancel")
        self.assertTrue(self.store.change(jid, "wait", state="sending"))
        self.store.prepare_receipt(jid, "pending-cancel", "old", "prompt")
        # Legacy databases can contain this inconsistent combination; the current
        # transition API correctly forbids cancelling an in-flight task.
        self.store.db.execute("update jobs set state='cancel' where id=?", (jid,))
        self.store.db.commit()
        self.assertFalse(self.store.remove_task(jid))
        jid = self.add("foreign-cancel")
        self.assertTrue(self.store.action(jid, "cancel"))
        self.store.set(account="other")
        self.assertFalse(self.store.remove_task(jid))
        self.store.set(account="acct")
        self.store.db.execute("insert into dependencies values(?,?)", (self.add("child"), jid))
        self.assertFalse(self.store.remove_task(jid))

    def test_task_center_button_hides_already_cancelled_item(self):
        import tkinter as tk
        from tkinter import ttk
        from unittest.mock import patch
        from ccc import ui
        from tests.test_appointment_ui import walk

        jid = self.add("selected-cancelled")
        self.assertTrue(self.store.action(jid, "cancel"))
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: " + str(exc))
        try:
            wake = []
            ui.build(root, self.store, lambda: wake.append(True), lambda: False,
                     lambda _on: None, lambda: None)
            root.update()
            def find(text):
                return next(w for w in walk(root) if isinstance(w, (tk.Button, ttk.Button))
                            and (w.cget("text") == text or getattr(w,"ccc_view_title",None)==text))
            nav = find("任务中心")
            nav.invoke()
            root.update()
            tree = next(w for w in walk(root) if isinstance(w, ttk.Treeview)
                        and w.exists(str(jid)) and "kind" in w["columns"])
            tree.selection_set(str(jid))
            remove = find("移出列表…")
            with patch("ccc.ui.messagebox.askyesno", return_value=True) as ask:
                remove.invoke()
            self.assertIn("已取消", ask.call_args.args[1])
            self.assertTrue(wake)
            self.assertEqual(self.store.jobs(), [])
            find("概览").invoke()
            nav.invoke()
            root.update()
            self.assertFalse(tree.exists(str(jid)))
        finally:
            for callback in root.tk.call("after", "info"):
                root.after_cancel(callback)
            root.destroy()

    def test_cancelled_task_does_not_reappear_and_views_share_hidden_filter(self):
        jid = self.add("cancelled")
        self.assertTrue(self.store.remove_task(jid))
        self.assertFalse(self.store.action(jid, "wait"))
        self.assertFalse(self.store.remove_task(jid))
        rows = self.store.jobs()
        task_center = [j for j in rows]
        dashboard = [j for j in rows if j["state"] in
                     ("wait", "pause", "running", "sending", "check")]
        self.assertEqual({j["id"] for j in task_center}, {j["id"] for j in dashboard})
        self.assertNotIn(jid, {j["id"] for j in task_center})
        self.assertEqual(self.store.db.execute(
            "select state from jobs where id=?", (jid,)).fetchone()[0], "cancel")


if __name__ == "__main__":
    unittest.main()


