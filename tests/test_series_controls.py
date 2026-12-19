import unittest
from tests import test_periodic_queue as base
from ccc.repeat_limit import parse


class Controls(unittest.TestCase):
    setUp=base.Periodic.setUp
    tearDown=base.Periodic.tearDown

    def test_cancel_and_disable_repeat_clear_caps(self):
        self.db.edit(self.j,remaining=3)
        self.db.edit(self.j,pattern="")
        self.assertFalse(self.db.jobs()[0]["remaining"])
        self.db.edit(self.j,pattern="daily",remaining=2)
        self.db.action(self.j,"cancel")
        self.assertEqual(self.db.db.execute("select count(*) from series_caps").fetchone()[0],0)

    def test_manual_daily_series_ends_on_3rd_success(self):
        self.db.add("limited","do",str(self.file.parent),"gpt-6-luna","low",pattern="daily",remaining=3)
        for n in (3,2,1):
            rows=[r for r in self.db.jobs() if r["title"]=="limited" and r["state"]=="wait"]
            row,=rows
            self.assertEqual(row["remaining"],n)
            self.db.change(row["id"],"wait",state="running")
            self.db.change(row["id"],"running",state="done")
        self.assertEqual([j["state"] for j in self.db.jobs() if j["title"]=="limited"],["done"]*3)

    def test_input(self):
        for invalid in ("-1","10000","1.3","x","５"):
            with self.assertRaises(ValueError):
                parse(invalid)
        self.assertEqual([parse(x) for x in (" ","0","23"," 5 ")],[0,0,23,5])
