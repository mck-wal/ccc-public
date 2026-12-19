import json
import tempfile
import unittest
from pathlib import Path

from ccc.outcome import recorded_failure
from ccc.rpc import Rpc
from tests import test_engine as base


def failed():
    return {"type":"commandExecution","status":"failed","exitCode":-1,
            "aggregatedOutput":"Failed to create unified exec process: app runtime provisioning service is unavailable; private"}


class RuntimeReview(unittest.TestCase):
    def test_scheduler_only_holds_evidence(self):
        rpc=Rpc().for_scheduler()
        rpc._notice(dict(method="item/completed",params=dict(threadId="new",turnId="t2",item=failed())))
        self.assertIsNone(rpc.next_event(0))
        self.assertIsNone(rpc.command_state("other","t2"))
        self.assertNotIn("private",str(rpc._command_states))
        self.assertTrue(rpc.command_state("new","t2"))
        rpc._notice(dict(method="item/completed",params=dict(threadId="new",turnId="t2",
                    item=dict(type="commandExecution",status="completed",exitCode=0))))
        self.assertFalse(rpc.command_state("new","t2"))

    def test_no_periodic_successor_after_runtime_failure(self):
        base.Tests.setUp(self)
        self.addCleanup(base.Tests.tearDown,self)
        self.db.add("demo","task",self.tmp.name,"gpt-6-luna","high",
                    pattern="daily",due=self.clock,remaining=3)
        self.e.step()
        self.r.command_state=lambda thread,turn: (thread,turn)==("new","t2")
        self.e.finish(self.db.jobs()[0],"completed","t2")
        self.assertEqual(["check"],[r["state"] for r in self.db.jobs()])
        self.assertNotIn("private",self.db.jobs()[0]["note"])

    def test_reconnect_only_matches_own_turn(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"log"
            def evt(tid,key):
                item=dict(type="CommandExecution",status="failed",exit_code=-1,
                          aggregated_output=failed()["aggregatedOutput"])
                return json.dumps(dict(type="event_msg",payload=dict(type="item_completed",
                    thread_id=tid,turn_id=key,item=item)))+"\n"
            p.write_text(evt("one","a")+evt("two","b"),encoding="utf8")
            self.assertTrue(recorded_failure(p,"one","a"))
            self.assertFalse(recorded_failure(p,"one","b"))
