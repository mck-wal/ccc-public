import json,unittest,tempfile
from pathlib import Path
from ccc.context_read import read
from ccc.store import Store
class Context(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file=Path(tmp.name)/'sample.jsonl'
    def event(self,kind,**data):
        with self.file.open('a',encoding='utf-8') as f:
            print(json.dumps(dict(type='event_msg',payload=dict(type=kind,**data))),file=f)
    def test_last_not_sum(self):
        self.event('token_count',info=dict(last_token_usage=dict(total_tokens=801),model_context_window=1000,total_token_usage=dict(total_tokens=70000)))
        self.assertEqual(read(self.file)['used'],801)
        self.event('context_compacted')
        self.assertIsNone(read(self.file)['used'])
    def test_truncated_unknown(self):
        self.file.write_bytes(b'A'*550000+b'\n{"type":"compacted"}\n')
        self.event('context_compacted')
        self.assertEqual(read(self.file),dict(used=None,window=None,compactions=1,truncated=True))
    def test_missing(self):
        self.assertIsNone(read(self.file)['window'])
    def test_not_persistent(self):
        db=Store(self.file)
        db.publish_context([dict(thread_id='test')])
        rows=db.context_rows()
        rows[0]['thread_id']='x'
        self.assertEqual(db.context_rows()[0]['thread_id'],'test')
        db.close()
        db=Store(self.file)
        self.assertFalse(db.context_rows())
        db.close()
