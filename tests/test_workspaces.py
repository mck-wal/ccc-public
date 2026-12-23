"""Exercise the actual quota parser, scheduler, DB and final gates without a network or desktop."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from ccc import quota, workspaces
from ccc.detect import Watch
from ccc.engine import Engine
from ccc.store import Store
from ccc.workspaces import account_key, WorkspaceError
from tests.test_engine import Driver
from tests.test_quota import usage_reply, NOW

PERSON = "person-a-private"
PLUS = "personal-billing-id"
TEAM = "business-billing-id"
PRO = "pro-billing-id"


class Login(Driver):
    def __init__(self):
        super().__init__()
        self.user = PERSON
        self.now = NOW
        self.visit(PLUS, "plus")
        self.pulses = []
        self.opened = {}
        self.receipts = []
        self.switch_before_turn = None
        self.after_gap = None

    def visit(self, key, plan, five=6, week=4, **restrictions):
        self.key, self.plan, self.billing_plan = key, plan, plan
        self.five, self.week = five, week
        self.route = key
        self.restrictions = restrictions

    def wait(self, seconds):
        self.now += seconds
        if self.after_gap:
            after, self.after_gap = self.after_gap, None
            after()
        return False

    def call(self, method, params=None, **kw):
        if method == "account/read":
            return {"userId": self.user,
                    "account": {"type": "chatgpt", "email": "alice@example.invalid",
                                "planType": self.plan, "workspaceName": "private customer name"},
                    "workspaceRouting": {"chatgptAccountId": self.route}}
        if method == "account/rateLimits/read":
            return usage_reply(five=self.five, week=self.week, account_id=self.key,
                               five_reset=(self.opened.get(self.key,self.now) if self.five else self.now)+18000,
                               week_reset=self.now+500000,
                               planType=self.billing_plan, **self.restrictions)
        raise AssertionError(method)

    def trigger(self, rpc, before_send=None):
        ref = super().trigger(rpc, before_send)
        self.pulses.append(self.key)
        self.opened[self.key] = self.now
        return ref

    def create(self, *args):
        return "new-" + self.key

    def send_new(self, rpc, tid, prompt, *args):
        if self.switch_before_turn:
            hook, self.switch_before_turn = self.switch_before_turn, None
            hook()
        rpc.before_turn()
        self.receipts.append((self.key, tid))
        return dict(thread_id=tid, turn_id="turn-" + tid)


class WorkspaceFlow(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "ccc.sqlite3"
        self.r = Login()
        self.patch = patch("ccc.quota.time.time", side_effect=lambda: self.r.now)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.s = Store(self.path)
        self.s.set(queue=True, timer=True, recovery=True, wrap_enabled=False)
        self.e = self.engine()
        self.addCleanup(self.cleanup)

    def engine(self):
        e = Engine(self.s, self.r, quota, self.r, lambda: self.r.now)
        e.watch = SimpleNamespace(home=self.root, scan=lambda *args, **kwargs: None)
        e.stop.wait = self.r.wait
        return e

    def cleanup(self):
        self.e.release()
        self.s.close()

    def restart(self):
        self.cleanup()
        self.s = Store(self.path)
        self.e = self.engine()
        self.s.set(quota={}, last_probe=0)

    def add(self, thread="", **kwargs):
        return self.s.add("task", "authorized", str(self.root), "gpt-6.2-sol", "high",
                          thread_id=thread, turn_id="old" if thread else "", **kwargs)

    def probe(self):
        return self.e.probe(self.r)

    def tick(self):
        self.e.schedule(self.r)

    def test_personal_business_pro_and_two_teams_are_separate(self):
        for owner, wire, label in ((PLUS,"plus","Plus"),(TEAM,"team","Business"),
                                    ("other-business","business","Business"),(PRO,"pro","Pro")):
            self.r.visit(owner, wire, five=11+len(self.s.workspace_plans()))
            q = self.probe()
            self.assertEqual((q["account"],q["plan"],q["state"]), (account_key(owner),label,"active"))
            self.assertEqual(len(self.s.history(0)),1)
            self.assertIn(label,self.s.workspace_label())
        self.assertEqual(len(self.s.workspace_plans()), 4)
        self.assertEqual(self.s.history(0,account=account_key(PLUS))[0]["five"], 11)
        dumped = "\n".join(self.s.db.iterdump())
        for raw in (PERSON, PLUS, PRO, TEAM, "alice@example.invalid", "private customer name"):
            self.assertNotIn(raw, dumped)

    def test_same_workspace_plan_upgrade_preserves_window_and_task_identity(self):
        self.r.five = 0
        self.tick()
        before = self.s.get("last_anchor")
        job = self.add(due=self.r.now + 9000)
        self.r.visit(PLUS,"pro",five=0)
        self.tick()
        self.assertEqual(self.r.pulses,[PLUS])
        self.assertEqual(self.s.get("last_anchor"),before)
        self.assertEqual(self.s.current_jobs()[0]["id"],job)
        self.assertEqual(self.s.openings()[0]["plan"], "Plus")
        self.assertEqual(self.s.get("quota")["plan"],"Pro")

    def test_open_once_per_workspace_even_after_restart_and_late_receipt(self):
        for owner,plan in ((PLUS,"plus"),(TEAM,"team"),(PRO,"pro")):
            self.r.visit(owner,plan,0)
            self.tick()
            self.tick()
            self.assertEqual(len(self.s.openings()),1)
            self.assertEqual(self.s.openings()[0]["account"],account_key(owner))
        self.assertEqual(self.r.pulses,[PLUS,TEAM,PRO])
        old=self.s.openings(account=account_key(PLUS))[0]
        self.s.opening(old["ts"], total=37)
        self.assertIsNone(self.s.openings()[0]["total"])
        self.restart()
        self.r.visit(PLUS,"plus",0)
        self.tick()
        self.assertEqual(self.r.pulses,[PLUS,TEAM,PRO])
        self.assertEqual(self.s.openings()[0]["total"],37)
        self.r.five=12
        self.probe()
        self.assertEqual(self.s.openings()[0]["state"],"confirmed")
        self.assertNotEqual(self.s.openings(account=account_key(TEAM))[0]["state"],"confirmed")

    def test_switched_mid_sampling_never_opens(self):
        self.probe()
        self.r.five=0
        self.r.after_gap=lambda:self.r.visit(TEAM,"team",0)
        with self.assertRaises(PermissionError):
            self.tick()
        self.assertFalse(self.r.pulses)
        self.assertEqual(self.s.get("account"),account_key(PLUS))
        self.assertEqual(self.s.get("quota"),{"state":"unknown"})

    def test_no_cross_user_even_if_business_account_id_unchanged(self):
        self.r.visit(TEAM,"team")
        self.probe()
        self.add("held")
        self.r.user="another-person"
        with self.assertRaises(WorkspaceError):
            self.tick()
        self.assertIsNone(self.e.owner)
        self.assertFalse(self.r.receipts)
        self.assertEqual(self.s.current_jobs()[0]["state"],"wait")

    def test_new_account_without_confirmed_user_cannot_take_over(self):
        self.probe()
        self.r.visit(TEAM,"team")
        for uid in ("",None,"someone-else"):
            with self.subTest(uid=uid):
                self.r.user=uid
                with self.assertRaises(WorkspaceError):
                    self.tick()
        self.assertEqual(self.s.get("account"),account_key(PLUS))
        self.assertFalse(self.r.pulses)

    def test_route_and_plan_disagreement_fail_closed(self):
        self.probe()
        self.r.visit(TEAM,"team")
        self.r.route=PLUS
        with self.assertRaises(WorkspaceError):
            self.tick()
        self.r.route=TEAM
        self.r.billing_plan="pro"
        with self.assertRaises(WorkspaceError):
            self.tick()
        self.r.billing_plan="business"
        self.assertEqual(self.probe()["plan"],"Business")

    def test_unknown_working_plan_name_is_never_persisted(self):
        self.r.visit(TEAM,"untrusted value")
        self.assertEqual(self.probe()["plan"],"")
        self.assertNotIn("untrusted value","\n".join(self.s.db.iterdump()))

    def test_quota_recovery_only_advances_the_original_workspace(self):
        self.r.five=100
        self.probe()
        self.add("personal-thread",due=self.r.now+18000,quota_hint=("five",self.r.now+60))
        self.r.now+=75
        self.r.visit(TEAM,"team")
        self.tick()
        self.assertFalse(self.r.receipts)
        self.assertEqual(self.s.jobs()[0]["due"],NOW+18000)
        self.add("business-thread")
        self.tick()
        self.assertEqual(self.r.receipts,[(TEAM,"business-thread")])
        self.r.visit(PLUS,"plus",five=94)
        self.tick()
        self.tick()
        self.assertEqual(self.r.receipts,[(TEAM,"business-thread"),(PLUS,"personal-thread")])
        self.assertEqual(self.s.recoveries(0),{"已启动":1})
        self.assertEqual(self.s.recoveries(0,account=account_key(TEAM)),{"已启动":1})
        self.assertEqual(self.s.workspace_queue()[1],1)

    def test_running_appointment_in_other_workspace_does_not_block(self):
        self.probe()
        self.add()
        self.tick()
        self.r.visit(TEAM,"team")
        self.tick()
        self.add()
        self.tick()
        self.assertEqual([key for key,_ in self.r.receipts],[PLUS,TEAM])
        self.assertEqual(len(self.s.current_jobs()),1)
        self.assertEqual(len(self.s.jobs()),2)
        self.assertEqual({j["state"] for j in self.s.jobs()},{"running"})
        self.e.step()
        self.assertEqual(len(self.r.receipts),2)

    def test_team_spend_control_weekly_limit_and_missing_week_are_not_bypassed(self):
        for kw in ({"week":100},{"spendControlReached":True},{"allowed":False},
                   {"rateLimitReachedType":"workspace_owner_credits_depleted"},{"secondary":None}):
            self.r.visit(TEAM,"team",five=0,**kw)
            self.tick()
            self.assertIn(self.s.get("quota")["state"], ("blocked","unknown"))
            self.assertFalse(self.r.pulses)
        self.assertIsNone(self.s.get("quota")["week_used"])
        self.assertEqual(self.s.get("quota")["five_used"],0)

    def test_no_cross_workspace_dependency_edit_or_action(self):
        self.probe()
        old=self.add()
        self.r.visit(TEAM,"team")
        self.probe()
        with self.assertRaises(ValueError):
            self.add(parent_id=old)
        with self.assertRaises(ValueError):
            self.s.edit(old,prompt="not original")
        self.assertFalse(self.s.action(old,"pause"))
        self.assertFalse(self.s.current_jobs())

    def test_workspace_change_inside_final_callback_is_unsent_and_recoverable(self):
        self.probe()
        self.add("old-thread")
        self.r.switch_before_turn=lambda:self.r.visit(TEAM,"team")
        self.tick()
        self.assertFalse(self.r.receipts)
        self.assertEqual(self.s.jobs()[0]["state"],"wait")
        self.assertEqual(self.s.jobs()[0]["submission"],"not_sent")
        self.assertIsNone(self.s.pending(self.r.now))
        self.tick()
        self.assertFalse(self.r.receipts)
        self.r.visit(PLUS,"plus")
        self.tick()
        self.assertEqual(self.r.receipts,[(PLUS,"old-thread")])

    def test_only_known_tokens_count_in_workspace_window(self):
        self.probe()
        for i,key in enumerate((PLUS,TEAM,None)):
            self.s.record_usage(dict(thread_id=f"thread-{i}",turn_id=f"turn-{i}",model="m",title="x"),
                dict(input_tokens=i+10,cached_input_tokens=0,output_tokens=1,reasoning_output_tokens=0,total_tokens=i+11),
                verified_owner=key)
        self.assertEqual(len(self.s.usage_rows()),3)
        self.assertEqual([r["total"] for r in self.s.workspace_usage()],[11])
        self.r.visit(TEAM,"business")
        self.probe()
        self.assertEqual([r["total"] for r in self.s.workspace_usage()],[12])
        self.s.remember_usage_owners({"thread-1":account_key(PLUS)})
        self.assertFalse(self.s.workspace_usage())

    def test_fresh_workspace_clears_catalog_sections_and_pending_hint(self):
        self.probe()
        owner=self.s.get("account")
        hint={"account":owner,"pool":"codex","until":self.r.now+200}
        self.s.set(catalog={"x":["low"]},catalog_account=owner,resume_probe=hint)
        self.s.publish_native_sections(owner,{"id":"section"})
        self.s.publish_context([{"title":"workspace private"}])
        self.r.visit(TEAM,"team")
        self.probe()
        self.assertFalse(self.s.get("catalog") or self.s.get("resume_probe"))
        self.assertIsNone(self.s.native_section_rows())
        self.assertFalse(self.s.context_rows())
        self.assertFalse(self.e._save_catalog({"old":["low"]},owner))
        self.r.visit(PLUS,"plus")
        self.probe()
        self.assertEqual(self.s.get("resume_probe"),hint)

    def test_legacy_first_switch_requires_independent_user_proof(self):
        previous=account_key(PLUS)
        self.s.set(account=previous)
        self.r.visit(TEAM,"team")
        with self.assertRaises(WorkspaceError):
            self.probe()
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as c:
            c.execute("create table threads(creator_account_id,creator_user_id)")
            c.execute("insert into threads values(?,?)",(PLUS,PERSON))
            c.commit()
        self.assertEqual(self.probe()["account"],account_key(TEAM))
        self.assertEqual(self.s.get("profile_user"),workspaces.user_key(PERSON))

    def test_migration_preserves_old_identifiers_and_builds_consistent_backup(self):
        self.cleanup()
        db=self.root/"old.sqlite3"
        key=account_key(PLUS)
        with closing(sqlite3.connect(db)) as c:
            c.executescript("""create table cfg(k text primary key,v text not null);
                create table jobs(id integer primary key,kind,title,prompt,cwd,model,effort,account,thread_id,
                turn_id,source,state,pos,due,note,sent,attempts);
                create table samples(ts integer primary key,five real,week real,five_reset integer,week_reset integer);
                insert into samples values(100,29,32,900,1200);
                create table restores(ts integer,turn text unique,outcome text);
                insert into restores values(100,'old','done');
                create table openings(ts real primary key,state text);
                insert into openings values(100,'confirmed');""")
            c.execute("insert into cfg values('account',?)",(json.dumps(key),))
            c.commit()
        self.path=db
        self.s=Store(db)
        self.e=self.engine()
        self.assertTrue(self.s.upgrade_copy)
        with closing(sqlite3.connect(self.s.upgrade_copy)) as copy:
            self.assertEqual(copy.execute("select count(*) from samples").fetchone(),(1,))
            self.assertNotIn("account",[r[1] for r in copy.execute("pragma table_info(samples)")])
        self.assertEqual(len(self.s.history(0)),1)
        self.assertEqual(self.s.recoveries(0),{"done":1})
        self.assertEqual(len(self.s.openings()),1)
        self.probe()
        self.r.visit(TEAM,"business")
        self.probe()
        self.assertFalse(self.s.openings())
        self.assertFalse(self.s.recoveries(0))
        self.restart()
        self.assertIsNone(self.s.upgrade_copy)
        self.assertEqual(self.s.history(0,account=key)[0]["five"],29)
        self.assertEqual(tuple(self.s.db.execute("pragma quick_check").fetchone()),("ok",))

    def test_reversed_durations_and_legacy_pool_are_explicit(self):
        data=usage_reply(five=21,week=82)
        bucket=data["rateLimits"]
        bucket["primary"],bucket["secondary"]=bucket["secondary"],bucket["primary"]
        data.pop("rateLimitsByLimitId")
        snapshot=quota._snapshot(data,"codex")
        self.assertEqual((snapshot["five"]["used"],snapshot["week"]["used"]),(21,82))
        self.assertTrue(quota.dispatch_available(data,"codex",data["accountId"]))
        self.assertFalse(quota.dispatch_available(data,"premium",data["accountId"]))

    def test_stale_writer_cannot_send_after_login_moves(self):
        self.probe()
        self.add("held")
        actual_login=Login()
        actual_login.visit(TEAM,"team")
        self.r.Rpc=lambda isolated=False:actual_login if isolated else self.r
        self.tick()
        self.assertEqual(self.s.jobs()[0]["state"],"wait")
        self.assertFalse(self.r.receipts)
        self.assertFalse(self.s.pending(self.r.now))
        self.assertTrue(self.e.refresh.is_set())

    def test_stale_opening_connection_cannot_reserve_new_workspace(self):
        self.r.five=0
        self.probe()
        actual_login=Login()
        actual_login.visit(TEAM,"team",0)
        self.r.Rpc=lambda isolated=False:actual_login if isolated else self.r
        with self.assertRaises(WorkspaceError):
            self.e._opening_quota(self.r,PLUS,"codex")
        self.assertFalse(self.s.openings())
        self.assertFalse(self.r.pulses)

    def test_same_workspace_different_creator_cannot_resume(self):
        self.probe()
        with closing(sqlite3.connect(self.root/"state_5.sqlite")) as c:
            c.execute("create table threads(id,creator_account_id,creator_user_id,sandbox_policy,approval_mode,archived)")
            c.executemany("insert into threads values(?,?,?,?,?,0)",[
                ("t1",PLUS,PERSON,"profile","never"),("t2",PLUS,"not-me","profile","never"),
                ("t3",PLUS,None,"profile","never"),("t4",TEAM,PERSON,"profile","never")])
            c.commit()
        watch=Watch(self.root)
        watch.profile_user=self.s.get("profile_user")
        self.assertEqual(watch.permissions("t1",PLUS),("profile","never"))
        for tid in ("t2","t3","t4"):
            with self.assertRaises(PermissionError):
                watch.permissions(tid,PLUS)

    def test_reset_appointment_waits_for_its_own_account(self):
        self.r.five=100
        self.probe()
        moment=self.r.now+18000
        due=self.s._reset_due(moment)
        self.add(due=due,reset_trigger=("five",moment,100))
        self.r.now+=120
        self.r.visit(TEAM,"team",five=1)
        self.tick()
        self.assertEqual(self.s.jobs()[0]["due"],due)
        self.assertFalse(self.r.receipts)
        self.r.visit(PLUS,"plus",five=1)
        self.tick()
        self.assertEqual(self.r.receipts,[(PLUS,"new-"+PLUS)])

    def test_foreign_pending_receipt_is_untouched_until_switch_back(self):
        self.probe()
        job=self.add("held")
        self.s.change(job,"wait",state="sending")
        nonce=self.s.prepare_receipt(job,"held","old","authorized")
        self.s.change(job,"sending",state="check")
        old=self.s.pending(self.r.now)
        self.r.visit(TEAM,"business")
        self.tick()
        self.assertIsNone(self.s.pending(self.r.now))
        self.assertFalse(self.s.reconcile(old,"wrong",self.r.now))
        self.assertFalse(self.s.defer_receipt(old,self.r.now))
        self.assertFalse(self.s.recoveries(0))
        self.r.visit(PLUS,"plus")
        self.probe()
        self.assertEqual(self.s.pending(self.r.now)["nonce"],nonce)
        self.assertTrue(self.s.reconcile(old,"confirmed",self.r.now))
        self.assertFalse(self.r.receipts)

    def test_business_limits_report_specific_reasons_and_no_raw_error_text(self):
        for options,expected in (({"spendControlReached":True},"消费上限"),
                ({"rateLimitReachedType":"workspace_owner_credits_depleted"},"点数已用尽"),
                ({"week":100},"每周"), ({"five":100},"五小时"), ({"secondary":None},"未确认每周"),
                ({"rateLimitReachedType":"redacted reason"},"暂不允许")):
            self.r.visit(TEAM,"team",**options)
            q=self.probe()
            self.assertIn(expected,q.get("reason",""))
            self.assertNotIn("redacted reason",repr(q))
            self.assertNotIn(q["state"],("idle","active"))

    def test_history_choice_never_rebinds_or_dispatches(self):
        from ccc.workspace_ui import HistoryScope
        from ccc.cards_ui import _account_choice_pairs
        self.probe()
        self.s.opening(NOW,total=37)
        self.r.visit(TEAM,"team",five=55)
        self.probe()
        scope=object.__new__(HistoryScope)
        scope.store=self.s
        scope.pinned=None
        scope.choices={}
        scope.box=Mock()
        scope.hint=Mock()
        scope.selection=Mock()
        scope.render=Mock()
        scope.update()
        self.assertEqual(scope.history()[0]["five"],55)
        first=next(name for name,value in scope.choices.items() if value==account_key(PLUS))
        self.assertIn("Plus",first)
        scope.selection.get.return_value=first
        scope._select(None)
        self.assertEqual(scope.history()[0]["five"],6)
        self.assertEqual(scope.openings()[0]["total"],37)
        self.assertIn("历史读数",scope.hint.configure.call_args.kwargs["text"])
        self.assertEqual(self.s.get("account"),account_key(TEAM))
        self.assertFalse(self.r.pulses or self.r.receipts)
        names=_account_choice_pairs([],[],account_key(TEAM),self.s.workspace_plans())
        self.assertIn("Business",names[0][0])
        self.assertIn("Plus",names[1][0])

    def test_mixed_backup_can_only_import_drafts_for_the_verified_workspace(self):
        from ccc import backup,restore
        self.probe()
        self.add()
        self.r.visit(TEAM,"team")
        self.probe()
        self.add()
        copy=self.root/"both.sqlite3"
        backup.snapshot(self.path,copy)
        with closing(Store(self.root/"new.sqlite3")) as target:
            target.activate_workspace(account_key(PLUS),"codex",workspaces.user_key(PERSON),"Plus","")
            drafts,_=restore.preview(target,copy)
            self.assertEqual([r["account"] for r in drafts],[account_key(PLUS)])
            self.assertEqual(restore.apply(target,drafts),1)
            self.assertEqual(target.current_jobs()[0]["state"],"pause")
            target.set(profile_user=workspaces.user_key("someone-else"))
            with self.assertRaises(ValueError):
                restore.preview(target,copy)

    def test_limit_hints_use_duration_not_slot_when_available(self):
        from ccc.detect import _quota_schedule
        for minutes,expected in ((300,"five"),(10080,"week"),(100,None)):
            self.assertEqual(_quota_schedule({"codex":{"primary":{"used_percent":100,
                "window_minutes":minutes,"resets_at":NOW+900}}},NOW),(NOW+900,expected))
