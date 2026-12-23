"""Exercise workspace handoff on local queues only; never call Codex or launch a process."""
import unittest
from unittest.mock import Mock

from ccc.detect import Watch
from ccc.rpc import Rpc
from tests.test_workspaces import WorkspaceFlow as _Flow, Login, PLUS, TEAM
from ccc.workspaces import account_key, WorkspaceError


class Wire(Rpc):
    def __init__(self, side):
        super().__init__()
        self.side=side
    def __enter__(self): return self
    def __exit__(self,*exc): pass
    def call(self,method,params=None,**kw):
        return self.side.call(method,params,**kw)


class WorkspaceDispatchEdges(unittest.TestCase):
    setUp, engine, cleanup, add, probe = _Flow.setUp, _Flow.engine, _Flow.cleanup, _Flow.add, _Flow.probe

    def test_fast_preflight_account_switch_requeues_then_submits_once(self):
        self.probe()
        self.e._async_jobs=True
        self.add("held")
        actual=Login()
        writer=Wire(actual)
        self.r.Rpc=lambda isolated=False:Wire(self.r) if isolated else writer
        normal=writer.call
        def moved(method,params=None,**kw):
            if method=="account/rateLimits/read":
                actual.visit(TEAM,"business")
            return normal(method,params,**kw)
        writer.call=moved
        self.e.dispatch(self.s.jobs()[0])
        self.assertEqual((self.s.jobs()[0]["state"], self.s.jobs()[0]["submission"]),("wait","not_sent"))
        self.assertTrue(self.e.refresh.is_set())
        self.assertFalse(self.r.receipts)
        self.assertIsNone(self.s.pending(self.r.now))
        writer.call=normal
        actual.visit(PLUS,"plus")
        self.e.dispatch(self.s.jobs()[0])
        self.e.dispatch(self.s.jobs()[0])
        self.assertEqual(self.r.receipts,[(PLUS,"held")])

    def test_fresh_login_mismatch_before_new_appointment_creates_no_empty_shell(self):
        self.probe()
        self.e._async_jobs=True
        self.add()
        other=Login()
        other.visit(TEAM,"business")
        self.r.Rpc=lambda isolated=False:Wire(other if isolated else self.r)
        self.r.create=Mock(wraps=self.r.create)
        self.e.dispatch(self.s.jobs()[0])
        self.r.create.assert_not_called()
        self.assertFalse(self.s.jobs()[0]["thread_id"])
        self.assertEqual(self.s.jobs()[0]["state"],"wait")
        self.assertFalse(self.r.receipts)

    def test_unknown_post_submission_result_stays_fenced_across_workspaces(self):
        self.probe()
        self.e._async_jobs=True
        job=self.add("held")
        self.r.Rpc=lambda isolated=False:Wire(self.r)
        submitted=[]
        def lost_receipt(rpc,tid,previous,prompt,*args):
            submitted.append(rpc.before_turn())
            self.r.visit(TEAM,"business")
            raise WorkspaceError("workspace changed before receipt")
        self.r.resume=lost_receipt
        self.e.dispatch(self.s.jobs()[0])
        self.assertEqual((self.s.jobs()[0]["state"],self.s.jobs()[0]["submission"]),("check","unknown"))
        self.assertTrue(self.s.receipt_status(job))
        self.probe()
        self.r.visit(PLUS,"plus")
        self.probe()
        self.e.dispatch(self.s.jobs()[0])
        self.assertEqual(len(submitted),1)
        self.assertTrue(self.s.receipt_status(job))

    def test_credit_recovery_with_percentages_below_100_opens_only_readback(self):
        self.r.visit(TEAM,"business",five=4,week=3,rateLimitReachedType="workspace_member_credits_depleted")
        self.probe()
        self.e.watch=Watch(self.root)
        self.r.now+=60
        self.r.visit(TEAM,"business",five=4,week=3)
        self.probe()
        self.assertEqual(self.s.get("resume_probe"),{"account":account_key(TEAM),"pool":"codex","until":self.r.now+300})
        self.assertFalse(self.r.receipts or self.r.pulses or self.s.jobs())

    def test_credit_recovery_does_not_cross_workspace_or_accept_missing_week(self):
        self.r.visit(TEAM,"business",five=4,week=3,spendControlReached=True)
        self.probe()
        self.e.watch=Watch(self.root)
        self.r.now+=60
        self.r.visit(PLUS,"plus")
        self.probe()
        self.assertFalse(self.s.get("resume_probe"))
        self.r.visit(TEAM,"business",five=4,week=3,secondary=None)
        self.probe()
        self.assertFalse(self.s.get("resume_probe"))
        self.assertFalse(self.r.receipts or self.r.pulses or self.s.jobs())

del _Flow
