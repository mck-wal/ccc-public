import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ccc.store import Store
from ccc import account_index

T = 1797638400

def row(total=120, status=None, stamp=T):
    r = dict(completed_at=stamp, input_tokens=total-20,
             cached_input_tokens=5, output_tokens=20,
             reasoning_output_tokens=3, total_tokens=total)
    if status is not None:
        r['usage_status'] = status
    return r

class RecordedUsageTests(unittest.TestCase):
    def test_failed_and_completed_once_after_reimport(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Store(Path(tmp)/'metrics.sqlite3')
            try:
                batch={'bad':row(120,'failed'),'good':row(100,'completed')}
                s.record_batch('thread','model','test',batch)
                s.record_batch('thread','model','test',batch)
                got = {r['turn']:(r['total'],r['usage_status']) for r in s.usage_rows()}
                self.assertEqual(got,{'bad':(120,'failed'),'good':(100,'completed')})
            finally:
                s.close()

    def test_legacy_status_enriched_only_on_matching_identity_time_and_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Store(Path(tmp)/'metrics.sqlite3')
            try:
                s.record_batch('thread','model','test',{'old':row()})
                s.record_batch('other-thread','model','test',{'old':row(status='failed')})
                s.record_batch('thread','model','test',{'old':row(status='failed',stamp=T+1)})
                self.assertEqual(s.usage_rows()[0]['usage_status'],'unknown')
                s.record_batch('thread','model','test',{'old':row(status='completed')})
                self.assertEqual(s.usage_rows()[0]['usage_status'],'completed')
                s.record_batch('thread','model','test',{'old':row(status='failed')})
                self.assertEqual(s.usage_rows()[0]['usage_status'],'completed')
            finally:
                s.close()

    def test_other_codex_home_cache_never_visible(self):
        db={'one':dict(home_key='A',thread_key='a',rows=[dict(turn='a',ts=T)]),
            'two':dict(home_key='B',thread_key='b',rows=[dict(turn='b',ts=T)])}
        with patch.object(account_index,'_CACHE',db):
            self.assertEqual([r['turn'] for r in account_index._snapshot('A',{})],['a'])
            self.assertEqual([r['turn'] for r in account_index._snapshot('B',{})],['b'])
            self.assertEqual(account_index._snapshot('C',{}),[])
