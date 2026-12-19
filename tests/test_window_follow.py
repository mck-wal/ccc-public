import json
import unittest
from tests import test_engine as base
from ccc.engine import Engine
from ccc.detect import candidate
from ccc.store import Store

class WindowFollow(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown

    def sample(self,state,used,end,weekly=20,weekly_end=None):
        def read(rpc,pool):
            rpc.call("account/rateLimits/read")
            return dict(account="a",pool=pool,state=state,five_reset=end,five_used=used,
                        week_used=weekly,week_reset=weekly_end or self.clock+100000,
                        retry_at=end if state=="blocked" else None)
        self.r.read=read

    def test_rearm_only_once_after_observed_boundary_even_after_restart(self):
        end=self.clock+18000
        self.sample("idle",0,end)
        self.e.schedule(self.r)
        self.clock+=50
        self.sample("active",5,end)
        self.e.schedule(self.r)
        self.assertEqual(self.db.get("last_anchor")["confirmed_reset"],end)
        self.db.close()
        self.db=Store(self.path)
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.clock)
        self.clock+=300
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.clock+=300
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)
        self.clock=end+1
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,2)

    def test_unconfirmed_attempt_remains_fenced(self):
        self.db.set(last_anchor={"at":self.clock-600,"account":"a"})
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,0)

    def test_previous_version_active_sample_survives_launcher_reset(self):
        self.db.set(last_anchor={"at":self.clock-300,"account":"a"},
                    quota=dict(account="a",pool="codex",state="active",five_reset=self.clock+17700),
                    last_probe=self.clock-100)
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.clock)
        self.db.set(quota={},last_probe=0)
        expected=self.clock+17700
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual(self.db.get("last_anchor")["confirmed_reset"],expected)
        self.assertEqual(self.r.anchors,0)
        self.clock=expected+1
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,1)

    def test_new_active_or_weekly_only_no_pulse(self):
        self.sample("active",18,self.clock+5000)
        self.e.schedule(self.r)
        self.sample("active",1,self.clock+18000,0,self.clock+600000)
        self.e.schedule(self.r)
        self.assertEqual(self.r.anchors,0)
        self.assertEqual(self.db.get("next_probe"),self.clock+60)

    def waiting(self,key="five",due=None):
        return self.db.add("resume","",self.tmp.name,"gpt-6.2-sol","high",
            thread_id="orig",turn_id="old",due=due or self.clock+7200,
            quota_hint=(key,self.clock+60))

    def test_blocked_then_early_release_and_ready_job_first(self):
        self.waiting()
        self.sample("blocked",100,self.clock+7200)
        self.e.schedule(self.r)
        self.assertEqual(self.e.next_read,self.clock+45)
        self.clock+=90
        self.sample("idle",0,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual([t for t,_ in self.r.sent],["orig"])
        self.assertEqual(self.r.anchors,0)

    def test_no_early_run_while_stale_blocked_or_in_cooldown(self):
        old=self.clock+800
        self.waiting(due=old)
        self.db.set(timer=False)
        self.sample("active",1,self.clock+18000)
        self.e.schedule(self.r)
        self.clock+=100
        for state,used,end in (("active",98,old),("active",1,old),("unknown",0,old+500),
                               ("blocked",0,old+500),("active",96,old+500)):
            self.sample(state,used,end)
            self.e.schedule(self.r)
        self.assertEqual(self.db.jobs()[0]["due"],old)
        self.assertFalse(self.r.sent)

    def test_weekly_recovery_does_not_advance_booking_or_network(self):
        start=self.clock
        self.waiting("week")
        self.db.add("scheduled","work",self.tmp.name,"gpt-6.2-sol","high",due=start+500)
        self.db.add("retry","",self.tmp.name,"gpt-6.2-sol","high",
                    thread_id="net",turn_id="t",network=True,due=start+600)
        self.clock+=70
        self.sample("active",4,start+3000,1,start+600000)
        self.e.probe(self.r)
        self.assertEqual([j["due"] for j in self.db.jobs()],[self.clock,start+500,start+600])

    def test_paused_and_cancelled_waits_preserved(self):
        jid=self.waiting()
        self.db.action(jid,"pause")
        self.clock+=100
        self.sample("active",5,self.clock+18000)
        self.e.schedule(self.r)
        self.assertEqual(self.db.jobs()[0]["state"],"pause")
        self.db.action(jid,"cancel")
        self.e.schedule(self.r)
        self.assertEqual(self.db.jobs()[0]["state"],"cancel")
        self.assertFalse(self.r.sent)

    def test_watcher_tags_only_known_pool(self):
        path=self.path.with_suffix(".jsonl")
        for pool in ("codex","other"):
            events=[dict(type="token_count",rate_limits={"limit_id":pool,"primary":
                    {"used_percent":100,"resets_at":self.clock+300}}),
                    dict(type="task_complete",completed_at=self.clock,turn_id="q",
                    error={"codex_error_info":"usage_limit_exceeded"})]
            path.write_text("".join(json.dumps(dict(type="event_msg",payload=p))+"\n" for p in events))
            result=candidate(path,self.clock-1,include_window=True)
            self.assertEqual(result[3],"five" if pool=="codex" else None)

    def appointment(self,key,end,used,**opts):
        due=((end+59)//60)*60
        return self.db.add("scheduled","work",self.tmp.name,"gpt-6.2-sol","high",
                           due=due,reset_trigger=(key,end,used),**opts)

    def test_weekly_reset_releases_resume_and_appointment_without_opening_pulse(self):
        original=self.clock+8400
        self.db.set(queue=True)
        self.waiting("week",due=original)
        job=self.appointment("week",original,100)
        self.sample("blocked",22,self.clock+4000,100,original)
        self.e.schedule(self.r)
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[1]["id"],job)
        self.clock+=100
        self.sample("active",25,self.clock+3900,3,self.clock+603000)
        self.e.schedule(self.r)
        self.assertEqual([item[0] for item in self.r.sent],["orig","new"])
        self.assertEqual(next(j for j in self.db.jobs() if j["id"]==job)["due"],self.clock)
        self.assertEqual(self.r.anchors,0)

    def test_selected_window_can_recover_while_the_other_still_blocks(self):
        original=self.clock+4000
        self.db.set(queue=True,timer=False)
        job=self.appointment("five",original,80)
        self.clock+=60
        self.sample("blocked",2,self.clock+17700,100,self.clock+8300)
        self.e.schedule(self.r)
        self.assertFalse(self.r.sent)
        self.assertEqual(self.db.jobs()[0]["reset_window"],"five")
        self.db.close()
        self.db=Store(self.path)
        self.e=Engine(self.db,self.r,self.r,self.r,lambda:self.clock)
        self.clock+=60
        self.sample("active",85,self.clock+17640,2,self.clock+603000)
        self.e.probe(self.r)
        self.assertEqual((self.db.jobs()[0]["id"],self.db.jobs()[0]["due"]),(job,self.clock))

    def test_idle_moving_clock_and_unknown_or_other_account_do_not_advance(self):
        original=self.clock+18000
        job=self.appointment("five",original,0)
        due=self.db.jobs()[0]["due"]
        self.clock+=75
        self.sample("idle",0,self.clock+18000,30,self.clock+603000)
        self.e.probe(self.r)
        self.assertEqual(self.db.jobs()[0]["due"],due)
        q=dict(account="other",pool="codex",state="active",five_used=1,
               five_reset=self.clock+8000,week_used=2,week_reset=self.clock+50000)
        self.assertEqual(self.db.refresh_waits(q,self.clock),0)
        self.assertEqual(self.db.jobs()[0]["id"],job)

    def test_two_window_resume_stays_blocked_until_both_available(self):
        jid=self.waiting("both")
        self.clock+=75
        self.sample("blocked",100,self.clock+5000,1,self.clock+603000)
        self.e.schedule(self.r)
        self.assertFalse(self.r.sent)
        self.clock+=45
        self.sample("active",1,self.clock+17900,3,self.clock+602900)
        self.e.schedule(self.r)
        self.assertEqual([item[0] for item in self.r.sent],["orig"])
        self.assertEqual(self.db.jobs()[0]["id"],jid)
        self.assertEqual(self.r.anchors,0)

    def test_fixed_time_edit_clears_reset_following(self):
        end=self.clock+8000
        jid=self.appointment("week",end,70)
        fixed=self.clock+12000
        self.db.edit(jid,due=fixed)
        self.clock+=80
        self.sample("active",2,self.clock+17000,0,self.clock+610000)
        self.e.probe(self.r)
        self.assertEqual(self.db.jobs()[0]["due"],fixed)
        self.assertIsNone(self.db.jobs()[0]["reset_window"])
