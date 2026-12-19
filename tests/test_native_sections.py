"""Windows native sidebar appointment tests, without creating real sessions."""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from ccc import native_sections, restore
from ccc.backup import snapshot
from ccc.store import Store
from tests import test_appointment, test_appointment_ui

SID = "section-1"


class SectionTests(unittest.TestCase):
    def test_reads_all_sections_and_disambiguates_names_and_unavailable(self):
        class Rpc:
            def call(self, method, params, timeout):
                ident = "1" if not params.get("cursor") else "2"
                return {"data":[{"id":ident,"name":"同名"}],
                        "nextCursor":"next" if ident=="1" else None}
        rows=native_sections.fetch(Rpc())
        self.assertEqual(rows,{"1":"同名","2":"同名"})
        self.assertEqual(set(native_sections.choices(rows,"deleted").values()),
                         {"","1","2","deleted"})

    def test_store_edit_same_account_visibility_and_backup_preserve_section(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            source=Store(base/"queue.sqlite3")
            target=Store(base/"restored.sqlite3")
            try:
                source.set(account="a")
                target.set(account="a")
                source.publish_native_sections("a",{SID:"分区"})
                self.assertEqual(source.native_section_rows(),{SID:"分区"})
                source.set(account="b")
                self.assertIsNone(source.native_section_rows())
                source.set(account="a")
                job=source.add("","相同正文",folder,"","",section_id=SID)
                source.add("","相同正文",folder,"","")
                self.assertTrue(source.edit(job,section_id="updated"))
                snapshot(source.path,base/"backup.sqlite3")
                rows,_=restore.preview(target,base/"backup.sqlite3")
                self.assertEqual(restore.apply(target,rows),2)
                self.assertEqual([r["section_id"] for r in target.jobs()],["updated",""])
                self.assertTrue(source.edit(job,section_id=""))
                self.assertEqual(source.jobs()[0]["section_id"],"")
            finally:
                source.close()
                target.close()

    def test_native_dialog_defaults_and_picker_visible_then_saves_section_id(self):
        fixture=test_appointment_ui.AppointmentUiTests()
        try:
            fixture.setUp()
            fixture.set_recommended()
            fixture.db.publish_native_sections("demo",{SID:"工作区一"})
            dialog=fixture.open_dialog()
            picker=fixture.chooser(dialog,"Codex 分区")
            footer=test_appointment_ui.widget_with_text(dialog,"保存预约").master
            self.assertTrue(picker.winfo_ismapped())
            self.assertLessEqual(picker.winfo_rooty()+picker.winfo_height(),footer.winfo_rooty())
            self.assertEqual(picker.get(),native_sections.DEFAULT_LABEL)
            picker.set("工作区一")
            next(w for w in test_appointment_ui.walk(dialog) if isinstance(w,tk.Text)).insert("1.0","正文")
            test_appointment_ui.widget_with_text(dialog,"保存预约").invoke()
            [job]=fixture.db.jobs()
            self.assertEqual((job["section_id"],job["folder"],job["cwd"]),(SID,"",fixture.tmp.name))
        finally:
            fixture.doCleanups()

    def exercise_dispatch(self, *, listed=True, persist=True, manual_move=False, repeating=False):
        fixture=test_appointment.NativeQueueTests()
        fixture.setUp()
        try:
            driver=fixture.driver
            calls=driver.rpc_calls
            old=driver.call
            section=None
            reads_after_move=0
            def call(method, params=None, timeout=30):
                nonlocal section,reads_after_move
                if method=="threadSection/list":
                    calls.append((method,params))
                    return {"data":[{"id":SID,"name":"分区"}] if listed else []}
                if method=="thread/section/move":
                    calls.append((method,params))
                    self.assertEqual(params,{"threadId":test_appointment.THREAD_ID,"sectionId":SID})
                    if persist:
                        section={"id":SID}
                    return {}
                result=old(method,params,timeout)
                if method=="thread/read":
                    if section is not None:
                        reads_after_move+=1
                    result["thread"]["section"]=({"id":"manual"} if manual_move and reads_after_move>=3 else section)
                return result
            driver.call=call
            fixture.db.add("","正文",fixture.tmp.name,"","",section_id=SID,
                           **({"pattern":"daily","due":fixture.clock,"remaining":2} if repeating else {}))
            fixture.e.dispatch(fixture.db.jobs()[0])
            job=fixture.db.jobs()[0]
            if repeating and job["state"]=="running":
                fixture.db.change(job["id"],"running",state="done")
                [next_job]=[j for j in fixture.db.jobs() if j["id"]!=job["id"]]
                self.assertEqual(next_job["section_id"],SID)
            return [m for m,_ in calls],job
        finally:
            fixture.tearDown()

    def test_moves_to_exact_section_before_one_first_message_and_recurs(self):
        calls,job=self.exercise_dispatch(repeating=True)
        self.assertEqual(job["state"],"running")
        self.assertEqual(calls.count("thread/section/move"),1)
        self.assertEqual(calls.count("turn/start"),1)
        self.assertLess(calls.index("threadSection/list"),calls.index("thread/start"))
        self.assertLess(calls.index("thread/section/move"),calls.index("turn/start"))

    def test_deleted_or_unverified_or_changed_section_never_sends(self):
        for kwargs in (dict(listed=False),dict(persist=False),dict(manual_move=True)):
            with self.subTest(kwargs=kwargs):
                calls,job=self.exercise_dispatch(**kwargs)
                self.assertEqual((job["state"],job["section_id"]),("pause",SID))
                self.assertIn("正文未发送",job["note"])
                self.assertNotIn("turn/start",calls)
                if kwargs.get("listed") is False:
                    self.assertNotIn("thread/start",calls)
