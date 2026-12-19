import json,sqlite3,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock
from ccc.backup import snapshot
from ccc.conflict import active,same_dir
from ccc.store import Store
from tests import test_engine as base

class Maintenance(unittest.TestCase):
    def test_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'jobs.db'
            db=Store(p)
            try:
                db.set(account='example')
                db.add('wal test','body',folder,'gpt-6.2-sol','high')
                dest=p.with_suffix('.sqlite3')
                self.assertTrue(snapshot(p,dest).is_file())
                with self.assertRaises(FileExistsError):snapshot(p,dest)
                con=sqlite3.connect(dest)
                try:
                    self.assertEqual(con.execute('select title from jobs').fetchone()[0],'wal test')
                finally:con.close()
            finally:db.close()
    def test_markers(self):
        self.assertTrue(same_dir('C:/Work/Plan','c:/work/plan/'))
        self.assertFalse(same_dir('C:/','c:/'))
        self.assertFalse(same_dir('C:/Work','C:/Work/project'))
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'test.jsonl'
            for kind,expected in [('task_started',True),('turn_aborted',False),('task_started',True),('task_complete',False)]:
                with p.open('a') as f:print(json.dumps(dict(type='event_msg',payload=dict(type=kind))),file=f)
                self.assertIs(active(p,time.time()),expected)
            self.assertIsNone(active(p,time.time()+1900))

class Busy(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add
    def test_held(self):
        self.db.set(avoid_busy=True)
        self.e.watch.busy=Mock(return_value="busy")
        self.add()
        self.e.step()
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]['due'],self.clock+90)
