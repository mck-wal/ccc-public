import tempfile,time,unittest
from pathlib import Path
from ccc.store import Store
class Periodic(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.file=Path(td.name)/"db"
        self.db=Store(self.file)
        self.db.set(account='test')
        self.j=self.db.add("daily","original",td.name,"gpt-6-luna","low",
                           pattern="daily",due=int(time.time())-86400*5,priority=0,group="demo")
    def tearDown(self):
        self.db.close()
    def test_missed(self):
        self.db.change(self.j,'wait',state='running')
        self.db.change(self.j,'running',state='done')
        self.assertFalse(self.db.change(self.j,'running',state='done'))
        self.db.close()
        self.db=Store(self.file)
        old,new=self.db.jobs()
        self.assertFalse(old['pattern'])
        self.assertTrue(time.time()<new['due']<=time.time()+86401)
        self.assertEqual((new['priority'],new['folder'],new['thread_id']),(0,'demo',''))
    def test_preserve(self):
        self.db.change(self.j,'wait',state='running')
        self.db.change(self.j,'running',state='wait',kind='resume',prompt='continue')
        self.assertEqual(len(self.db.jobs()),1)
        self.db.change(self.j,'wait',state='running')
        self.db.change(self.j,'running',state='done')
        self.assertEqual(self.db.jobs()[1]['prompt'],'original')
    def test_cancel(self):
        self.db.action(self.j,'cancel')
        self.assertFalse(self.db.jobs()[0]['pattern'])
    def test_edit(self):
        self.db.edit(self.j,pattern='weekly',prompt="changed")
        self.assertEqual(self.db.jobs()[0]['pattern'],'weekly')
        self.db.edit(self.j,pattern='')
        self.assertFalse(self.db.jobs()[0]['pattern'])
