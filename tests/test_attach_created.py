import unittest
from tests import test_engine as base
from ccc.store import Store

class AttachCreated(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_configuration_disconnect_keeps_thread_for_manual_requeue(self):
        calls=[]
        jid=self.add()
        def create(rpc,*args):
            calls.append("create")
            rpc.on_created("attached")
            raise TimeoutError("private")
        self.r.create=create
        self.e.step()
        row=self.db.jobs()[0]
        self.assertEqual((row["thread_id"],row["state"]),("attached","check"))
        self.assertIn("未发送",row["note"])
        self.assertFalse(self.r.sent)
        self.assertIsNone(self.r.on_created)
        self.assertTrue(self.db.action(jid,"wait"))
        self.r.turn=None
        self.r.status="empty"
        self.e.step()
        self.assertEqual(calls,["create"])
        self.assertEqual(self.r.sent,[("attached","do")])

    def test_reopen_during_settings_update(self):
        j=self.add()
        self.db.change(j,"wait",state="sending")
        self.db.attach_created(j,"saved")
        self.db.close()
        self.db=Store(self.path)
        job,=self.db.jobs()
        self.assertEqual((job["state"],job["thread_id"]),("check","saved"))
        self.assertFalse(self.db.pending(self.clock))

    def test_rejects_overwrite_and_duplicate_ids(self):
        a,b=self.add(),self.add()
        self.db.change(a,"wait",state="sending")
        self.db.change(b,"wait",state="sending")
        self.db.attach_created(a,"one")
        for j,tid in ((a,"two"),(b,"one"),(b,"")):
            with self.assertRaises(ValueError):
                self.db.attach_created(j,tid)
        self.assertEqual([r["thread_id"] for r in self.db.jobs()],["one",""])
