from tests import test_engine as base
from ccc import restore,backup
from ccc.store import Store
from ccc.deadline_ui import parse
import unittest


class Boundaries(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown

    def book(self):
        return self.db.add("time","job",self.tmp.name,"gpt-test","medium",deadline=self.clock+5)

    def test_expiry_while_probing_before_create(self):
        self.book()
        read=self.r.read
        def probe(*args):
            if self.db.jobs()[0]["state"]=="sending":
                self.clock+=5
            return read(*args)
        self.r.read=probe
        self.e.step()
        self.assertFalse(self.r.live or self.r.sent)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")

    def test_cutoff_just_before_turn(self):
        job=self.book()
        def send(rpc,*args):
            self.clock+=5
            rpc.before_turn()
            self.fail("no turn after deadline")
        self.r.send_new=send
        self.e.step()
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.assertIsNone(self.db.receipt_status(job))
        self.db.edit(job,deadline=0)
        self.assertTrue(self.db.action(job,"wait"))

    def test_backups_preserve_deadline(self):
        self.book()
        f=self.path.with_name("snapshot.sqlite")
        backup.snapshot(self.path,f)
        with_db=Store(self.path.with_name("fresh.sqlite"))
        try:
            with_db.set(account="a")
            rows,_=restore.preview(with_db,f)
            restore.apply(with_db,rows)
            self.assertEqual(with_db.jobs()[0]["deadline"],self.clock+5)
            self.assertEqual(with_db.jobs()[0]["state"],"pause")
        finally:
            with_db.close()

    def test_dates(self):
        self.assertEqual(parse("2028-02-29 19:00").day,29)
        for value in ("2026-02-29 19:00","2026/02/01","abc","2026-1-1 00:00","2026-12-12 24:00"):
            with self.assertRaises(ValueError):
                parse(value)
