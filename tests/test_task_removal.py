import unittest
from tests import test_engine as base


class TaskRemoval(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_safe_check_soft_hides_but_keeps_source_and_timeline(self):
        jid=self.add("original")
        self.db.db.execute("insert into schedules values(?,?,?,?)",(jid,"daily",self.clock,"resume"))
        self.db.db.execute("insert into series_caps values(?,?)",(jid,3))
        self.db.change(jid,"wait",state="check",note="原会话校验失败，正文未发送")
        self.assertTrue(self.db.remove_task(jid))
        self.assertEqual(self.db.jobs(),[])
        raw=self.db.db.execute("select state,hidden_at,source from jobs where id=?",(jid,)).fetchone()
        self.assertEqual((raw["state"],bool(raw["hidden_at"]),raw["source"]),("cancel",True,"original/old"))
        self.assertGreaterEqual(len(self.db.timeline(jid)),2)
        self.assertTrue(self.db.db.execute("select 1 from schedules where job=?",(jid,)).fetchone())
        self.assertTrue(self.db.db.execute("select 1 from series_caps where job=?",(jid,)).fetchone())
        self.assertFalse(self.db.queue_status())
        self.assertFalse(self.db.action(jid,"cancel"))

    def test_check_with_attempt_sent_or_pending_receipt_cannot_cancel_or_hide(self):
        for field,value in (("attempts",1),("sent","prompt")):
            jid=self.add("tid"+field)
            self.db.change(jid,"wait",state="check",**{field:value})
            self.assertFalse(self.db.action(jid,"cancel"))
            self.assertFalse(self.db.remove_task(jid))
        jid=self.add("receipt")
        self.db.change(jid,"wait",state="sending")
        self.db.prepare_receipt(jid,"receipt","old","prompt")
        self.db.change(jid,"sending",state="check")
        self.assertFalse(self.db.action(jid,"cancel"))
        self.assertFalse(self.db.remove_task(jid))

    def test_account_mismatch_and_dependencies_block_removal(self):
        jid=self.add("account")
        self.db.change(jid,"wait",state="check")
        self.db.set(account="other")
        self.assertFalse(self.db.action(jid,"cancel"))
        self.assertFalse(self.db.remove_task(jid))
        self.db.set(account="a")
        child=self.add()
        self.db.db.execute("insert into dependencies values(?,?)",(child,jid))
        self.assertFalse(self.db.remove_task(jid))

    def test_hidden_source_stays_deduplicated_after_restart(self):
        jid=self.add("tid")
        self.assertTrue(self.db.remove_task(jid))
        self.db.close()
        from ccc.store import Store
        self.db=Store(self.path)
        self.assertEqual(self.db.jobs(),[])
        self.assertIsNone(self.add("tid"))
