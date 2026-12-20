"""Jobs use a fast validated snapshot, not idle-window classification."""
import hashlib
from unittest import TestCase
from unittest.mock import patch

from ccc.quota import read_for_dispatch
from tests.test_quota import FakeRpc, usage_reply

OWNER="account-stable-123"


class SendQuotaGateTests(TestCase):
    def test_zero_after_recovery_uses_one_sample_no_wait_and_proves_neither_idle_nor_open(self):
        rpc=FakeRpc(usage_replies=[usage_reply(five=0,week=43)])
        with patch("ccc.quota.time.sleep") as sleep:
            q=read_for_dispatch(rpc,"codex",OWNER)
        self.assertEqual(q["account"],hashlib.sha256(OWNER.encode()).hexdigest()[:16])
        self.assertEqual(q["state"],"ready")
        self.assertEqual((q["five_used"],q["week_used"]),(0,43))
        self.assertEqual(rpc.calls,[("account/rateLimits/read",{"excludeResetCreditDetails":True})])
        sleep.assert_not_called()

    def test_weekly_cap_and_hard_blocks_remain_closed(self):
        for reply in (usage_reply(week=100),usage_reply(five=100),usage_reply(allowed=False),
                      usage_reply(spendControlReached=True),usage_reply(rateLimitReachedType="rate_limit_reached")):
            with self.subTest(reply=reply):
                self.assertEqual(read_for_dispatch(FakeRpc(usage_replies=[reply]),"codex",OWNER)["state"],"blocked")

    def test_corrupt_missing_or_mismatched_evidence_does_not_open_gate(self):
        for reply in (usage_reply(pool="other"),usage_reply(secondary=None),usage_reply(allowed=None),
                      usage_reply(spendControlReached="no"),usage_reply(rateLimitReachedType="")):
            with self.subTest(reply=reply):
                self.assertEqual(read_for_dispatch(FakeRpc(usage_replies=[reply]),"codex",OWNER)["state"],"unknown")
        with self.assertRaises(PermissionError):
            read_for_dispatch(FakeRpc(usage_replies=[usage_reply(account_id="another")]),"codex",OWNER)
        with self.assertRaises(PermissionError):
            read_for_dispatch(FakeRpc(usage_replies=[usage_reply(account_id=None)]),"codex",OWNER)
