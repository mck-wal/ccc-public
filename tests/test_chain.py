"""Legacy dependency tests seed tasks without retaining the retired bulk builder."""
import unittest
from tests import test_engine as base
from ccc import catalog


def legacy_jobs(store, rows, *, review=False):
    ids=[]
    for row in rows:
        jid=store.add(**row,parent_id=ids[-1] if ids else 0)
        if review and ids:
            with store.lock,store.db:
                store.db.execute("insert into step_review(child,parent) values(?,?)",(jid,ids[-1]))
        ids.append(jid)
    return ids


class Chain(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    def rows(self):
        self.db.set(catalog={"gpt-6-luna":["low"],"gpt-6.2-sol":["high"]})
        return [dict(title=t,prompt=t,model=m,effort=e,cwd=self.tmp.name,priority=1,due=0,group="Demo")
                for m,e,t in [("gpt-6-luna","low","one"),("gpt-6.2-sol","high","two")]]
    def test_steps(self):
        a,b=legacy_jobs(self.db,self.rows())
        self.assertEqual(self.db.jobs()[1]['parent_id'],a)
        self.e.step()
        self.assertEqual(self.r.sent,[('new','one')])
        self.assertFalse(self.e.eligible(self.db.jobs()[1]))
        self.db.change(a,'running',state='done')
        self.assertTrue(self.e.eligible(self.db.jobs()[1]))
    def test_preflight(self):
        legacy_jobs(self.db,self.rows())
        self.r.fetch_catalog=lambda r:{"gpt-6.2-sol":["high"]}
        self.e.step()
        self.assertFalse(self.r.sent or self.r.live)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
    def test_empty(self):
        self.r.call=lambda *a:dict(data=[])
        with self.assertRaises(ValueError):
            catalog.fetch(self.r)
