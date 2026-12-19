from unittest import TestCase
from unittest.mock import patch
from tests import test_chain as fixture
from tests.test_chain import legacy_jobs


class ChainScan(TestCase):
    setUp=fixture.Chain.setUp
    tearDown=fixture.Chain.tearDown
    rows=fixture.Chain.rows

    def test_one_snapshot_per_phase_when_all_steps_blocked(self):
        ids=legacy_jobs(self.db,self.rows()*15)
        self.db.action(ids[0],"pause")
        with patch.object(self.db,"jobs",wraps=self.db.jobs) as load:
            self.e.step()
            self.assertLessEqual(load.call_count,2)
        self.assertEqual(self.r.sent,[])

    def test_final_claim_rechecks_live_parent(self):
        a,b=legacy_jobs(self.db,self.rows())
        self.db.change(a,"wait",state="running")
        self.db.change(a,"running",state="done")
        original=self.db.jobs()
        index={j["id"]:j for j in original}
        self.assertTrue(self.e.eligible(index[b],index))
        self.db.change(a,"done",state="check")
        self.e.dispatch(index[b])
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[1]["state"],"wait")
