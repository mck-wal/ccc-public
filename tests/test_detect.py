import sqlite3
import json
import tempfile
import time
import unittest
from pathlib import Path
from ccc.detect import Watch
from ccc.store import Store

class IndexTests(unittest.TestCase):
    def test_ownership_and_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            sessions=root/"sessions"
            sessions.mkdir()
            store=Store(":memory:")
            self.addCleanup(store.close)
            base=int(time.time())
            store.set(since=base-20,account="acct",recovery=True)
            db=sqlite3.connect(root/"state_5.sqlite")
            db.execute("""create table threads(id,rollout_path,cwd,model,reasoning_effort,
            updated_at_ms,name,archived,source,model_provider,creator_account_id,updated_at,thread_source)""")
            for tid,owner,model,err,arch,source in [
                ("ok","own","gpt-6.2-sol","usage_limit_exceeded",0,"user"),
                ("foreign","other","gpt-6.2-sol","usage_limit_exceeded",0,"user"),
                ("archived","own","gpt-6.2-sol","usage_limit_exceeded",1,"user"),
                ("network","own","gpt-6.2-sol","other",0,"user"),
                ("agent","own","gpt-6.2-sol","usage_limit_exceeded",0,"subagent"),
                ("web","own","chatgpt-web/gpt-6.2-sol","usage_limit_exceeded",0,"user")]:
                f=sessions/("rollout-"+tid+".jsonl")
                f.write_text(json.dumps(dict(type="event_msg",payload=dict(
                    type="task_complete",completed_at=base+5,turn_id="t",error={"codex_error_info":err})))+"\n")
                db.execute("insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (tid,str(f),folder,model,"high",(base+5)*1000,"a",arch,"vscode","openai",owner,base+5,source))
            db.commit()
            db.close()
            for _ in range(2):
                Watch(folder).scan(store,"own","acct")
            self.assertEqual([j["thread_id"] for j in store.jobs()],["ok"])
            store.action(store.jobs()[0]["id"],"cancel")
            Watch(folder).scan(store,"own","acct")
            self.assertEqual([j["state"] for j in store.jobs()],["cancel"])


class OfficialFallbackTests(unittest.TestCase):
    def _fixture(self, latest, *, local_quota=False, local_marker=True, user_action=False,
                 raw_owners=("own","own"), advance_on_read=False):
        # Keep the temporary root alive through the test instance.
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        sessions=root/"sessions"
        sessions.mkdir()
        tid="thread-fallback"
        rollout=sessions/("rollout-"+tid+".jsonl")
        events=[]
        self.base=int(time.time())
        if local_quota:
            events.append(dict(type="event_msg",payload=dict(type="task_complete",completed_at=self.base-20,
                turn_id="old-turn",error={"codex_error_info":"usage_limit_exceeded"})))
        if user_action:
            events.append(dict(type="response_item",payload={"role":"user","content":[]}))
        if local_marker:
            marker_turn="new-turn" if local_quota else "official-turn"
            events.append(dict(type="event_msg",payload=dict(type="task_started",turn_id=marker_turn)))
        rollout.write_text("".join(json.dumps(e)+"\n" for e in events),encoding="utf-8")
        db=sqlite3.connect(root/"state_5.sqlite")
        db.execute("""create table threads(id,rollout_path,cwd,model,reasoning_effort,
            updated_at_ms,name,archived,source,model_provider,creator_account_id,updated_at,thread_source)""")
        db.execute("insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (tid,str(rollout),str(root),"gpt-6.2-sol","high",(self.base+10)*1000,"recent",0,
             "vscode","openai","own",self.base+10,"user"))
        db.commit(); db.close()
        store=Store(":memory:")
        self.addCleanup(store.close)
        store.set(since=self.base-120,account="acct",recovery=True)
        class Rpc:
            def __init__(self): self.raw_owners=iter(raw_owners)
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def call(self,method,params):
                if method=="account/rateLimits/read":
                    assert params=={"excludeResetCreditDetails":True}
                    return {"accountId":next(self.raw_owners)}
                if method=="thread/read":
                    return {"thread":{"id":tid,"cwd":str(root),"model":"gpt-6.2-sol","modelProvider":"openai"}}
                if method=="thread/turns/list":
                    if advance_on_read:
                        with rollout.open("a",encoding="utf-8") as output:
                            output.write(json.dumps(dict(type="response_item",payload={"role":"user","content":[]}))+"\n")
                    return {"data":[latest]}
                raise AssertionError(method)
        return root,store,Watch(root),lambda:Rpc()

    def test_official_latest_quota_recovers_missing_local_failure_record(self):
        latest={"id":"official-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        _,store,watch,rpc=self._fixture(latest,local_quota=False)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual([(j["thread_id"],j["turn_id"]) for j in store.jobs()],
                         [("thread-fallback","official-turn")])

    def test_verified_reset_backfills_thin_local_log_but_not_a_completed_turn(self):
        failed={"id":"official-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        _,store,watch,rpc=self._fixture(failed,local_marker=False)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual(store.jobs(),[])
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+101,recovered_quota=True)
        self.assertEqual([(j["thread_id"],j["turn_id"]) for j in store.jobs()],
                         [("thread-fallback","official-turn")])
        completed={"id":"manual-turn","status":"completed"}
        _,other_store,other_watch,other_rpc=self._fixture(completed,local_marker=False)
        other_watch.scan(other_store,"own","acct",rpc_factory=other_rpc,now=self.base+100,recovered_quota=True)
        self.assertEqual(other_store.jobs(),[])

    def test_recovery_of_allowlisted_old_thin_rollout_is_exact_and_deduplicated(self):
        failed={"id":"official-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        root,store,watch,rpc=self._fixture(failed)
        store.set(only_listed=True,allow_threads=["thread-fallback"])
        recovered_at=self.base+5*3600
        watch.scan(store,"own","acct",rpc_factory=rpc,now=recovered_at-1)
        self.assertEqual(store.jobs(),[])
        watch.scan(store,"own","acct",rpc_factory=rpc,now=recovered_at,recovered_quota=True)
        Watch(root).scan(store,"own","acct",rpc_factory=rpc,now=recovered_at+5,recovered_quota=True)
        self.assertEqual([(j["thread_id"],j["turn_id"],j["state"]) for j in store.jobs()],
                         [("thread-fallback","official-turn","wait")])

    def test_recovery_of_old_thin_rollout_respects_all_thread_mode(self):
        failed={"id":"official-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        root,store,watch,rpc=self._fixture(failed)
        self.assertFalse(store.get("only_listed"))
        self.assertEqual(store.get("allow_threads"),[])
        recovered_at=self.base+5*3600
        watch.scan(store,"own","acct",rpc_factory=rpc,now=recovered_at-1)
        self.assertEqual(store.jobs(),[])
        watch.scan(store,"own","acct",rpc_factory=rpc,now=recovered_at,recovered_quota=True)
        Watch(root).scan(store,"own","acct",rpc_factory=rpc,now=recovered_at+5,recovered_quota=True)
        self.assertEqual([(j["thread_id"],j["turn_id"],j["state"]) for j in store.jobs()],
                         [("thread-fallback","official-turn","wait")])

    def test_old_thin_rollout_remains_strict(self):
        matched={"id":"official-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        cases=(
            ("not selected in restricted mode",matched,{},
             {"only_listed":True,"allow_threads":["another-thread"]},5),
            ("explicit thread exclusion",matched,{},
             {"skip_threads":["thread-fallback"]},5),
            ("explicit model exclusion",matched,{},
             {"skip_models":["gpt-6.2-sol"]},5),
            ("no exact local turn",matched,{"local_marker":False},{},5),
            ("official latest changed",dict(matched,id="other-turn"),{},{},5),
            ("no official quota failure",dict(matched,status="completed"),{},{},5),
            ("not a terminal failure",dict(matched,status="inProgress"),{},{},5),
            ("unstructured quota error",dict(matched,error={"message":"usage limit"}),{},{},5),
            ("stale candidate",matched,{},{},7),
            ("another quota pool",matched,{},{"pool":"other"},5),
            ("different account before read",matched,{"raw_owners":("other","own")},{},5),
            ("different account after read",matched,{"raw_owners":("own","other")},{},5),
            ("missing account after read",matched,{"raw_owners":("own",None)},{},5),
            ("unidentified later local user action",matched,{"advance_on_read":True},{},5),
        )
        for case,latest,fixture,settings,hours in cases:
            with self.subTest(case=case):
                _,store,watch,rpc=self._fixture(latest,**fixture)
                store.set(**settings)
                watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+hours*3600,recovered_quota=True)
                self.assertEqual(store.jobs(),[])

    def test_manual_continuation_blocks_old_local_quota_fallback(self):
        latest={"id":"manual-turn","status":"completed","error":None}
        _,store,watch,rpc=self._fixture(latest,local_quota=True)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual(store.jobs(),[])

    def test_new_active_turn_blocks_old_quota_fallback(self):
        latest={"id":"manual-turn","status":"inProgress","error":None}
        _,store,watch,rpc=self._fixture(latest,local_quota=True)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual(store.jobs(),[])

    def test_new_local_turn_id_blocks_old_official_quota_fallback(self):
        latest={"id":"old-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        _,store,watch,rpc=self._fixture(latest,local_quota=True)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual(store.jobs(),[])

    def test_official_new_quota_turn_does_not_need_old_local_quota_id(self):
        latest={"id":"new-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        _,store,watch,rpc=self._fixture(latest,local_quota=True)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual([(j["thread_id"],j["turn_id"]) for j in store.jobs()],
                         [("thread-fallback","new-turn")])

    def test_unidentified_manual_user_action_blocks_old_quota_fallback(self):
        latest={"id":"old-turn","status":"failed","error":{"codexErrorInfo":"usageLimitExceeded"}}
        _,store,watch,rpc=self._fixture(latest,local_quota=True,local_marker=False,user_action=True)
        watch.scan(store,"own","acct",rpc_factory=rpc,now=self.base+100)
        self.assertEqual(store.jobs(),[])
