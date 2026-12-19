import unittest
from tests import test_engine as base
from ccc.reserve import parse, reason

class DispatchTests(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_dependency(self):
        a,b=self.add(),self.add()
        self.db.edit(b,parent_id=a,priority=0)
        self.assertFalse(self.e.eligible(self.db.jobs()[0]))
        with self.assertRaises(ValueError):
            self.db.edit(a,parent_id=b)
        self.db.change(a,'wait',state='done')
        self.assertTrue(self.e.eligible(self.db.jobs()[0]))

    def test_stopped_parent(self):
        a,b=self.add(),self.add()
        self.db.edit(b,parent_id=a)
        self.db.action(a,'cancel')
        self.e.step()
        self.assertFalse(self.r.sent)
        self.db.edit(b,parent_id=0)
        self.e.step()
        self.assertEqual(len(self.r.sent),1)

    def test_unknown_or_self(self):
        a=self.add()
        for parent in (a,100):
            with self.assertRaises(ValueError):
                self.db.edit(a,parent_id=parent)

    def test_reserves(self):
        self.add()
        self.db.set(reserves=parse("* 10 5"))
        self.e.step()
        self.assertFalse(self.r.sent)
        self.db.set(quota=dict(five_used=90,week_used=20))
        self.assertFalse(self.e.eligible(self.db.jobs()[0]))
        self.db.set(quota=dict(five_used=89,week_used=94))
        self.assertTrue(self.e.eligible(self.db.jobs()[0]))

    def test_rules(self):
        for value in ("* 110 0","model 1 1","* 5 0\n* 10 0","* 0 -1"):
            with self.assertRaises(ValueError):
                parse(value)
        rules=parse("* 10 5\ngpt-6-luna 0 0")
        self.assertFalse(reason("gpt-6-luna",rules,{}))
        self.assertTrue(reason("gpt-6-sol",rules,{}))
