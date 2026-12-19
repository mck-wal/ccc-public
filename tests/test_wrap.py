import hashlib
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from ccc.closing import check,low,PROMPT
from ccc.closing_ui import register
from ccc.store import Store
from ccc.rpc import Rpc
from ccc.wrap_hook import deliver


class Wrap(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name)
        self.path=self.folder/"db"
        self.s=Store(self.path)
        self.addCleanup(self.s.close)
        self.at=1800000000
        self.key=hashlib.sha256(b"owner").hexdigest()[:16]
        self.q=dict(account=self.key,pool="codex",five_used=95,week_used=12,
                    state="active",five_reset=self.at+1000)
        self.s.set(account=self.key,last_probe=self.at,quota=self.q)
        self.r=Mock()
        self.r.call.side_effect=lambda op,args,**kw: ({"accountId":"owner"} if op=="account/rateLimits/read"
                                                       else {"turnId":"t"})
        self.e=SimpleNamespace(s=self.s,client=self.r,owner="owner",now=lambda:self.at,stop=SimpleNamespace(is_set=lambda:False))
        self.j=self.s.add("test","test",str(self.folder),"gpt-6.2-sol","high",thread_id="a",turn_id="old")
        self.s.change(self.j,"wait",state="sending")
        self.s.change(self.j,"sending",state="running",turn_id="t")

    def test_boundary(self):
        for used,expected in [(94.99,False),(95,True),(98,True),(100,False),(None,False),(float("nan"),False)]:
            self.assertEqual(low(dict(self.q,five_used=used),self.at,5),expected)
        for params in (dict(state="blocked"),dict(week_used=100),dict(five_reset=self.at),dict(five_reset=None)):
            self.assertFalse(low(dict(self.q,**params),self.at,5))
        self.assertTrue(low(dict(self.q,five_used=90),self.at,10))

    def test_dedup(self):
        self.s.set(wrap_prompt="finish")
        for delta in [0,0,1,0,12000]:
            q=dict(self.q,five_reset=self.q["five_reset"]+delta)
            self.s.set(quota=q)
            check(self.e,q)
        calls=[c for c in self.r.call.call_args_list if c.args[0]=="turn/steer"]
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0].args[1],dict(expectedTurnId="t",threadId="a",input=[dict(type="text",text="finish")]))
        self.assertEqual(len(self.s.alerts),2)

    def test_low_quota_steers_each_job_only_through_its_connection(self):
        new=self.s.add("appointment","fixture",str(self.folder),"gpt-6.2-sol","high")
        self.s.change(new,"wait",state="sending",thread_id="appointment")
        self.s.change(new,"sending",state="running",turn_id="appointment-turn")
        another=Mock()
        another.call.side_effect=lambda op,args,**kw: ({"accountId":"owner"}
                                 if op=="account/rateLimits/read" else {"turnId":"appointment-turn"})
        self.e.client_for={"resume":self.r,"new":another}.get
        self.e.client=None
        check(self.e,self.q)
        first=[c.args[1]["threadId"] for c in self.r.call.call_args_list if c.args[0]=="turn/steer"]
        second=[c.args[1]["threadId"] for c in another.call.call_args_list if c.args[0]=="turn/steer"]
        self.assertEqual(first,["a"])
        self.assertEqual(second,["appointment"])

    def test_unknown(self):
        self.r.call.side_effect=[{"accountId":"owner"},TimeoutError()]
        check(self.e,self.q)
        check(self.e,self.q)
        self.assertEqual(self.r.call.call_count,2)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("select state from wrap_receipts where thread='a'").fetchone()[0],"unknown")
        db.close()

    def test_skips(self):
        for k,v in [("last_probe",self.at-91),("wrap_enabled",False),("account","other"),("paused",True),
                    ("skip_threads",["a"]),("only_listed",True),("skip_models",["gpt-6.2-sol"])]:
            orig=self.s.get(k)
            self.s.set(**{k:v})
            check(self.e,self.q)
            self.s.set(**{k:orig})
        self.r.call.assert_not_called()
        self.r.call.side_effect=[{"accountId":"other"}]
        check(self.e,self.q)
        self.assertEqual(self.r.call.call_count,1)
        self.s.change(self.j,"running",state="done")
        check(self.e,self.q)
        self.assertEqual(self.r.call.call_count,1)

    def test_hook(self):
        idx=self.folder/"index"
        db=sqlite3.connect(idx)
        db.execute("create table threads(id,model,creator_account_id,thread_source,archived)")
        for tid,owner,kind in [("a","owner","user"),("b","other","user"),("c","owner","subagent"),("d","owner","user")]:
            db.execute("insert into threads values(?,?,?,?,0)",(tid,"gpt-6.2-sol",owner,kind))
        db.commit()
        db.close()
        def hook(tid):
            return deliver(dict(session_id=tid,turn_id="t",hook_event_name="PostToolUse"),self.path,idx,self.at)
        self.s.set(wrap_prompt="custom")
        for tid in ("a","b","c","unknown"):
            self.assertIsNone(hook(tid))
        self.assertEqual(hook("d")["hookSpecificOutput"]["additionalContext"],PROMPT)
        self.assertIsNone(hook("d"))

    def test_register(self):
        path=self.folder/"hooks.json"
        path.write_text('{"hooks":{"Stop":[]}}')
        for _ in range(2):
            register(path,Path(__file__),Path(__file__))
        out=json.loads(path.read_text())["hooks"]
        self.assertEqual(out["Stop"],[])
        self.assertEqual(len(out["PostToolUse"]),1)
        self.assertEqual(len(list(self.folder.glob("hooks.before-*"))),1)

    def test_legacy(self):
        self.s.sample(self.q,self.at)
        self.s.db.execute("insert into events values(?,?)",(self.at,"已回读确认五小时窗口开启"))
        self.assertFalse(self.s.openings())
        self.s.sample(dict(self.q,five_reset=self.at+17980),self.at)
        self.assertEqual(self.s.openings()[0]["state"],"confirmed")
        self.s.opening(self.at-20,state="confirmed",total=12,reset=self.at+17980)
        self.assertEqual([r["total"] for r in self.s.openings()],[12])

    def test_no_invented_reset(self):
        with self.s.db:
            self.s.db.executemany("insert into events values(?,?)",[
                (self.at-30,"计时请求已受理，等待额度回读"),(self.at,"已回读确认五小时窗口开启")])
        row=self.s.openings()[0]
        self.assertEqual(row["ts"],self.at-30)
        self.assertIsNone(row["reset"])
        self.assertIsNone(row["total"])

    def test_counter(self):
        r=Rpc().for_scheduler()
        r._notice(dict(method="thread/tokenUsage/updated",params=dict(threadId="a",turnId="t",tokenUsage={"total":{"totalTokens":345}})))
        self.assertEqual(r.token_total("a","t"),345)
        self.assertIsNone(r.token_total("b","t"))
