import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ccc.detect import Watch
from ccc.follow import add,remove,view,collect
from ccc.store import Store

TID="11111111-1111-1111-1111-111111111111"
WHEN=1797073200

class Follow(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.s=Store(self.base/"ccc.sqlite")
        self.addCleanup(self.s.close)
        self.s.set(account="a")
        self.watch=Watch(self.base)
        self.file=self.base/"sessions"/("rollout-"+TID+".jsonl")
        self.file.parent.mkdir()
        db=sqlite3.connect(self.base/"state_5.sqlite")
        db.execute("create table threads(id text,model text,rollout_path text,creator_account_id text,archived int,thread_source text)")
        db.execute("insert into threads values(?,?,?,'owner',0,'user')",(TID,"gpt-test",str(self.file)))
        db.commit()
        db.close()
        with patch("ccc.follow.time.time",return_value=WHEN-10):
            add(self.s,"codex://threads/"+TID)
        tokens=dict(input_tokens=50,cached_input_tokens=20,output_tokens=12,reasoning_output_tokens=5,total_tokens=62)
        events=[dict(type="task_started",turn_id="one"),
                dict(type="token_count",info={"total_token_usage":tokens}),
                dict(type="task_complete",turn_id="one",completed_at=WHEN,last_agent_message="hidden text")]
        self.file.write_text("".join(json.dumps(dict(type="event_msg",timestamp="2026-12-12T11:00:00Z",payload=p))+"\n" for p in events))

    def test_reports_bounded_metadata_only(self):
        collect(self.s,self.watch,"owner",WHEN+10)
        collect(self.s,self.watch,"owner",WHEN+40)
        row,=view(self.s)
        self.assertEqual(row["ts"],WHEN)
        self.assertEqual(row["checked"],WHEN+40)
        self.assertEqual(row["model"],"gpt-test")
        self.assertNotIn("hidden text",repr(row))
        self.assertEqual([r["total"] for r in self.s.usage_rows()],[62])
        self.assertFalse(self.s.jobs())
        remove(self.s,TID)
        self.assertEqual(view(self.s),[])
        self.assertEqual(len(self.s.usage_rows()),1)

    def test_foreign_account_no_read(self):
        collect(self.s,self.watch,"other",WHEN+60)
        self.assertEqual(view(self.s)[0]["ts"],0)
        self.assertEqual(self.s.usage_rows(),[])

    def test_large_rollout_and_incomplete_tail(self):
        self.file.write_bytes(b"x"*600000+b"\n"+self.file.read_bytes()+b"[]\n{\n")
        collect(self.s,self.watch,"owner",WHEN+10)
        self.assertEqual(view(self.s)[0]["ts"],WHEN)

    def test_no_historical_charges(self):
        self.s.set(following={TID:WHEN+5})
        collect(self.s,self.watch,"owner",WHEN+60)
        self.assertEqual(view(self.s)[0]["ts"],WHEN)
        self.assertEqual(self.s.usage_rows(),[])

    def test_no_duplicates_no_arbitrary_paths(self):
        for invalid in ("",TID,"file:///c:/tmp/a","codex://threads/"+TID+"/../../"):
            with self.assertRaises(ValueError):
                add(self.s,invalid)

    def test_stale_registration_removed_during_read(self):
        def stop(path):
            remove(self.s,TID)
            return None
        with patch("ccc.follow.recent",side_effect=stop):
            collect(self.s,self.watch,"owner",WHEN+60)
        self.assertFalse(self.s.activity)
        self.assertEqual(view(self.s),[])
