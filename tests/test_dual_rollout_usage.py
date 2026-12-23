"""Cross-workspace accounting; fixtures contain no prompts or account credentials."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from ccc.backfill import Backfill,_session_file
from ccc.detect import Watch,candidate,_target_marks
from ccc.store import Store
from ccc.account_stats import combine_usage
from ccc.workspaces import account_key,user_key
from ccc.usage_scope import fingerprint
from ccc.turn_usage import history,UsageCursor
try:
    from compression import zstd
except ImportError:
    zstd=None

T=1798010000
A="11111111-1111-4111-8111-111111111111"
B="22222222-2222-4222-8222-222222222222"
C="33333333-3333-4333-8333-333333333333"
P=account_key("personal")
W=account_key("business")
def limit(a,b):
    return dict(limit_id="codex",primary=dict(window_minutes=300,resets_at=a),
                secondary=dict(window_minutes=10080,resets_at=b))
def line(kind,p):
    return json.dumps(dict(type=kind,payload=p)).encode()+b"\n"
def start(k):
    return line("event_msg",dict(type="task_started",turn_id=k))
def completed(k,ts,err=False):
    return line("event_msg",dict(type="task_complete",turn_id=k,completed_at=ts,
                                 error={"code":"quota"} if err else None))
def count(n,l):
    return line("event_msg",dict(type="token_count",info={"total_token_usage":{
        "input_tokens":n,"output_tokens":0,"reasoning_output_tokens":0,
        "cached_input_tokens":0,"total_tokens":n}},rate_limits=l))

class DualRollouts(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory();self.addCleanup(d.cleanup)
        self.home=Path(d.name);(self.home/"sessions").mkdir()
        self.s=Store(":memory:");self.addCleanup(self.s.close)
        self.s.set(account=P,profile_user=user_key("person"),metrics_since=T-20,users_since=T-20)
        for key,plan in ((P,"Plus"),(W,"Business")):
            self.s.db.execute("insert into workspaces(account,pool,plan) values(?,'codex',?)",(key,plan))
        self.s.db.commit()
        self.w=Watch(self.home);self.w.profile_user=user_key("person")
        self.db=sqlite3.connect(self.home/"state_5.sqlite")
        self.addCleanup(self.db.close)
        self.db.execute("create table threads(id,creator_account_id,creator_user_id,rollout_path,archived,model,updated_at,updated_at_ms,thread_source)")
        self.file=self.home/"sessions"/f"rollout-2026-12-23T12-23-05-{A}_{B}.jsonl"
        self.db.execute("insert into threads values(?,?,?,?,0,'m',?,?,'user')",(A,"business","person",str(self.file),T+5,T*1000))
        self.db.commit()
        self.lw=limit(T+1500,T+68000);self.lp=limit(T+6200,T+91000)
        self.meta=dict(id=A,creator_account_id="business",creator_user_id="person",account_scoped=True)
        self.body=start("a")+count(13,self.lw)+completed("a",T+1,True)+start("b")+count(32,self.lp)+completed("b",T+2)
        self.file.write_bytes(line("session_meta",self.meta)+self.body)
        self.sample(W,self.lw);self.sample(P,self.lp,3)
    def sample(self,key,l,drift=0):
        f,w=fingerprint(l)
        self.s.db.execute("insert into samples(ts,five,week,five_reset,week_reset,account,pool) values(?,1,2,?,?,?,'codex')",(T+drift,f+drift,w+drift,key))
        self.s.db.commit()
    def test_native_header_index_scope_and_second_id(self):
        self.assertEqual(self.w.session_file(self.file,A),self.file)
        self.assertIsNone(self.w.session_file(self.file,B))
        for key,new in (("id",B),("creator_user_id","other"),("creator_account_id","personal")):
            self.file.write_bytes(line("session_meta",dict(self.meta,**{key:new}))+self.body)
            self.assertIsNone(self.w.session_file(self.file,A))
        self.file.write_bytes(line("session_meta",self.meta)+self.body)
        self.w.profile_user=user_key("other")
        self.assertIsNone(self.w.session_file(self.file,A))
    def test_live_collector_while_in_other_verified_workspace_and_idempotence(self):
        self.w.agents(self.s,"personal")
        again=Watch(self.home);again.profile_user=self.w.profile_user
        again.agents(self.s,"personal")
        self.assertEqual([(r["turn"],r["total"]) for r in self.s.workspace_usage(account=P)],[("b",19)])
        self.assertEqual([(r["turn"],r["total"],r["usage_status"]) for r in self.s.workspace_usage(account=W)],[("a",13,"failed")])
        grouped={r["turn"]:r["account_key"] for r in combine_usage(self.s.usage_rows(),{A:W})}
        self.assertEqual(grouped,{"a":W,"b":P})
        self.assertEqual(len(self.s.jobs()),0)
    def test_out_of_scope_source_without_turn_evidence_not_sent(self):
        self.assertFalse(self.s.scope_permits_observation(A,"a",P,{fingerprint(self.lw)}))
        self.assertFalse(self.s.scope_permits_observation(A,"a",P,set()))
        self.assertTrue(self.s.scope_permits_observation(A,"a",W,{fingerprint(self.lw)}))
    def test_failed_turn_tail_does_not_reuse_prior_turn_marks_without_ledger(self):
        failed=line("event_msg",dict(type="task_complete",turn_id="b",completed_at=T+2,
                                     error={"codex_error_info":"usage_limit_exceeded"}))
        self.file.write_bytes(start("a")+count(13,self.lw)+completed("a",T+1)
                              +start("b")+count(32,self.lp)+failed)
        marks=set()
        result=candidate(self.file,T,include_window=True,scope_marks=marks)
        self.assertIsNotNone(result)
        self.assertEqual(marks,{fingerprint(self.lp)})
        self.assertTrue(self.s.scope_permits_observation(A,"b",P,marks))
        self.assertFalse(self.s.scope_permits_observation(A,"b",W,marks))
        self.assertEqual(_target_marks(self.file,"b"),marks)
        self.assertEqual(_target_marks(self.file,"a"),set())
        self.file.write_bytes(start("a")+count(13,self.lw)+completed("a",T+1)+start("b")+failed)
        self.assertEqual(_target_marks(self.file,"b"),set())
    def test_missing_and_mixed_pool_evidence_remains_visible_once_but_unassigned(self):
        body=start("mixed")+count(1,self.lw)+count(2,self.lp)+completed("mixed",T+1)
        body+=start("missing")+count(3,dict(limit_id="premium"))+completed("missing",T+2)
        self.file.write_bytes(line("session_meta",self.meta)+body)
        self.w.agents(self.s,"personal")
        self.assertEqual([(r["account_key"],r["total"]) for r in combine_usage(self.s.usage_rows(),{A:W})],
                         [("",1),("",2)])
    def test_upgrade_enriches_verified_existing_row_and_keeps_unreplayed_sibling_unknown(self):
        batch=history(self.file,T,include_recorded=True)
        legacy={t:{k:v for k,v in data.items() if k!="quota_marks"} for t,data in batch.items()}
        self.s.record_batch(A,"m","user",legacy,verified_owner="business")
        self.s.record_batch(A,"m","user",{"b":batch["b"]},verified_owner="business")
        self.assertEqual({r["turn"]:r["turn_account_key"] for r in self.s.usage_rows()},{"a":"","b":P})
        self.assertEqual(sum(r["total"] for r in self.s.usage_rows()),32)
        self.s.record_batch(A,"m","user",batch,verified_owner="business")
        self.assertEqual({r["turn"]:r["turn_account_key"] for r in self.s.usage_rows()},{"a":W,"b":P})
    def test_collision_across_accounts_unknown_and_recomputed_after_new_sample(self):
        self.w.agents(self.s,"personal")
        self.sample(P,self.lw,1)
        self.assertEqual({r["turn"]:r["turn_account_key"] for r in self.s.usage_rows()},{"a":"","b":P})
        self.assertFalse(self.s.workspace_usage(account=W))
    def test_bound_user_cannot_collect_other_seat_or_unknown_workspace(self):
        for col,value in (("creator_user_id","other"),("creator_account_id","other")):
            with self.db:self.db.execute("update threads set creator_user_id='person',creator_account_id='business'")
            with self.db:self.db.execute("update threads set "+col+"=?",(value,))
            self.w.agents(self.s,"personal")
            self.assertEqual(self.s.usage_rows(),[])
    @unittest.skipIf(zstd is None,"requires zstd")
    def test_compressed_backfill_idempotent_rejects_conflicting_header_and_corruption(self):
        archive=self.file.with_name(self.file.name+".zst")
        archive.write_bytes(zstd.compress(self.file.read_bytes()));self.file.unlink()
        for i in range(2):
            fill=Backfill();self.assertTrue(fill.request(P,T))
            while fill.step(self.s,self.w,"personal"):pass
        self.assertEqual(sum(r["total"] for r in self.s.usage_rows()),32)
        self.assertEqual([r["turn"] for r in self.s.workspace_usage(account=P)],["b"])
        archive.write_bytes(zstd.compress(line("session_meta",dict(self.meta,id=C))))
        self.assertIsNone(_session_file(self.w,self.file,A,False))
        archive.write_bytes(b"not zstd")
        self.assertIsNone(_session_file(self.w,self.file,A,False))
