import unittest, sqlite3
from tests import test_engine as base
from ccc import chain, catalog, split_steps

class Chain(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    def rows(self):
        self.db.set(catalog={"gpt-6-luna":["low"],"gpt-6.2-sol":["high"]})
        return [dict(title=t,prompt=t,model=m,effort=e,cwd=self.tmp.name,priority=1,due=0,group="Demo")
                for m,e,t in [("gpt-6-luna","low","one"),("gpt-6.2-sol","high","two")]]
    def test_steps(self):
        a,b=chain.enqueue(self.db,self.rows())
        self.assertEqual(self.db.jobs()[1]['parent_id'],a)
        self.e.step()
        self.assertEqual(self.r.sent,[('new','one')])
        self.assertFalse(self.e.eligible(self.db.jobs()[1]))
        self.db.change(a,'running',state='done')
        self.assertTrue(self.e.eligible(self.db.jobs()[1]))
    def test_invalid(self):
        rows=self.rows()
        rows[-1]["effort"]="invalid"
        with self.assertRaises(ValueError):
            chain.enqueue(self.db,rows)
        self.assertEqual(self.db.jobs(),[])
    def test_atomic(self):
        self.db.db.execute("create trigger fail before insert on dependencies begin select raise(abort,'fail');end")
        with self.assertRaises(sqlite3.IntegrityError):
            chain.enqueue(self.db,self.rows())
        self.assertFalse(self.db.jobs())
    def test_fence(self):
        self.assertEqual(len(split_steps.split("A\n~~~\n---\n~~~\n---\nB\ncode")),2)
    def test_preflight(self):
        chain.enqueue(self.db,self.rows())
        self.r.fetch_catalog=lambda r:{"gpt-6.2-sol":["high"]}
        self.e.step()
        self.assertFalse(self.r.sent or self.r.live)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
    def test_empty(self):
        self.r.call=lambda *a:dict(data=[])
        with self.assertRaises(ValueError):
            catalog.fetch(self.r)
