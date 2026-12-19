import hashlib
import unittest
from unittest.mock import patch

from ccc.quota import read


NOW = 1_800_000_000
ACCOUNT = {
    "account": {"type": "chatgpt", "email": "owner@example.com", "planType": "plus"},
    "userId": "user-stable-123",
}


def window(minutes, used, reset):
    return {"windowDurationMins": minutes, "usedPercent": used, "resetsAt": reset}


def usage_reply(*, five=0, week=12, five_reset=NOW + 18000, week_reset=NOW + 500000,
                allowed=True, account_id="account-stable-123", pool="codex", **bucket_fields):
    bucket = {
        "limitId": pool,
        "primary": window(300, five, five_reset),
        "secondary": window(10080, week, week_reset),
        "spendControlReached": False,
        "rateLimitReachedType": None,
    }
    bucket.update(bucket_fields)
    return {
        "accountId": account_id,
        "ordinaryUsageAllowed": allowed,
        "rateLimitsByLimitId": {pool: bucket},
        "rateLimits": bucket,
    }


class FakeRpc:
    def __init__(self, account_reply=ACCOUNT, usage_replies=()):
        self.account_reply = account_reply
        self.usage_replies = list(usage_replies)
        self.calls = []

    def call(self, method, params=None):
        self.calls.append((method, params))
        if method == "account/read":
            return self.account_reply
        if method == "account/rateLimits/read":
            value = self.usage_replies.pop(0)
            if isinstance(value, Exception):
                raise value
            return value
        raise AssertionError(f"unexpected RPC method {method}")


class QuotaReadTests(unittest.TestCase):
    def test_confirms_idle_only_with_two_fresh_window_samples(self):
        first = usage_reply(five_reset=NOW + 18000, week_reset=NOW + 500000)
        second = usage_reply(five_reset=NOW + 18022, week_reset=NOW + 500000)
        rpc = FakeRpc(usage_replies=[first, second])
        with patch("ccc.quota.time.time", side_effect=[NOW, NOW + 22]), patch("ccc.quota.time.sleep") as sleep:
            result = read(rpc)
        self.assertEqual(result["state"], "idle")
        self.assertEqual(result["five_used"], 0.0)
        self.assertEqual(result["week_used"], 12.0)
        self.assertEqual(result["five_reset"], NOW + 18022)
        self.assertEqual(result["account"], hashlib.sha256(b"account-stable-123").hexdigest()[:16])
        self.assertNotIn("owner@example.com", repr(result))
        self.assertEqual([call[0] for call in rpc.calls], ["account/read", "account/rateLimits/read", "account/rateLimits/read"])
        sleep.assert_called_once_with(22)

    def test_missing_second_weekly_reset_prevents_idle_classification(self):
        first = usage_reply(five_reset=NOW + 18000, week_reset=NOW + 500000)
        second = usage_reply(five_reset=NOW + 18022, week_reset=None)
        rpc = FakeRpc(usage_replies=[first, second])
        with patch("ccc.quota.time.time", side_effect=[NOW, NOW + 22]), patch("ccc.quota.time.sleep"):
            result = read(rpc)
        self.assertEqual(result["state"], "unknown")

    def test_fractional_positive_usage_is_active_without_display_rounding(self):
        rpc = FakeRpc(usage_replies=[usage_reply(five=0.04)])
        with patch("ccc.quota.time.time", return_value=NOW), patch("ccc.quota.time.sleep") as sleep:
            result = read(rpc)
        self.assertEqual(result["five_used"], 0.04)
        self.assertEqual(result["state"], "active")
        self.assertEqual(len(rpc.usage_replies), 0)
        sleep.assert_not_called()

    def test_second_sample_positive_usage_is_active(self):
        first = usage_reply(five=0, five_reset=NOW + 18000)
        second = usage_reply(five=0.04, five_reset=NOW + 17978)
        rpc = FakeRpc(usage_replies=[first, second])
        with patch("ccc.quota.time.time", side_effect=[NOW, NOW + 22]), patch("ccc.quota.time.sleep"):
            result = read(rpc)
        self.assertEqual(result["state"], "active")
        self.assertEqual(result["five_used"], 0.04)

    def test_stable_reset_timestamp_means_active_not_idle(self):
        first = usage_reply(five_reset=NOW + 17000)
        second = usage_reply(five_reset=NOW + 17000)
        rpc = FakeRpc(usage_replies=[first, second])
        with patch("ccc.quota.time.time", side_effect=[NOW, NOW + 22]), patch("ccc.quota.time.sleep"):
            result = read(rpc)
        self.assertEqual(result["state"], "active")

    def test_weekly_exhaustion_blocks_and_reports_reset(self):
        rpc = FakeRpc(usage_replies=[usage_reply(week=100, week_reset=NOW + 3000)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["retry_at"], NOW + 3000)

    def test_multiple_full_windows_use_latest_reset(self):
        rpc = FakeRpc(usage_replies=[usage_reply(five=100, week=100, five_reset=NOW + 1000, week_reset=NOW + 4000)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["retry_at"], NOW + 4000)

    def test_block_without_proven_reset_has_no_retry_time(self):
        reply = usage_reply(five=100, five_reset=None)
        rpc = FakeRpc(usage_replies=[reply])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["retry_at"])

    def test_backend_denial_is_blocked(self):
        rpc = FakeRpc(usage_replies=[usage_reply(allowed=False)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["retry_at"])

    def test_spend_control_uses_individual_limit_reset(self):
        rpc = FakeRpc(usage_replies=[usage_reply(spendControlReached=True,
                                                  individualLimit={"resetsAt": NOW + 7200})])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["retry_at"], NOW + 7200)

    def test_retry_time_is_unknown_if_any_blocking_cause_lacks_a_reset(self):
        rpc = FakeRpc(usage_replies=[usage_reply(five=100, five_reset=NOW + 1000,
                                                  spendControlReached=True, individualLimit={})])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["retry_at"])

    def test_workspace_credit_block_does_not_guess_retry(self):
        rpc = FakeRpc(usage_replies=[usage_reply(rateLimitReachedType="workspace_owner_credits_depleted")])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "blocked")
        self.assertIsNone(result["retry_at"])

    def test_account_change_between_samples_prevents_idle_classification(self):
        first = usage_reply(account_id="account-one", five_reset=NOW + 18000)
        second = usage_reply(account_id="account-two", five_reset=NOW + 18022)
        rpc = FakeRpc(usage_replies=[first, second])
        with patch("ccc.quota.time.time", side_effect=[NOW, NOW + 22]), patch("ccc.quota.time.sleep"):
            result = read(rpc)
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["account"], hashlib.sha256(b"account-one").hexdigest()[:16])

    def test_missing_rate_limit_account_id_cannot_prove_idle(self):
        rpc = FakeRpc(usage_replies=[usage_reply(account_id=None)])
        with patch("ccc.quota.time.time", return_value=NOW), patch("ccc.quota.time.sleep") as sleep:
            result = read(rpc)
        self.assertEqual(result["state"], "unknown")
        sleep.assert_not_called()

    def test_explicit_pool_is_selected_without_cross_pool_fallback(self):
        codex = usage_reply(pool="codex", five=1)
        premium = usage_reply(pool="premium", five=7)
        reply = {
            "accountId": "account-stable-123",
            "ordinaryUsageAllowed": True,
            "rateLimitsByLimitId": {"codex": codex["rateLimitsByLimitId"]["codex"],
                                    "premium": premium["rateLimitsByLimitId"]["premium"]},
            "rateLimits": codex["rateLimits"],
        }
        rpc = FakeRpc(usage_replies=[reply])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc, pool="premium")
        self.assertEqual(result["pool"], "premium")
        self.assertEqual(result["five_used"], 7.0)
        self.assertEqual(result["state"], "active")

    def test_missing_requested_pool_does_not_use_another_pool(self):
        rpc = FakeRpc(usage_replies=[usage_reply(pool="codex")])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc, pool="premium")
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["five_used"])

    def test_matching_legacy_bucket_is_read(self):
        reply = usage_reply(five=1)
        reply.pop("rateLimitsByLimitId")
        rpc = FakeRpc(usage_replies=[reply])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["five_used"], 1.0)
        self.assertEqual(result["state"], "active")

    def test_legacy_bucket_with_different_limit_id_is_rejected(self):
        reply = usage_reply(pool="premium", five=1)
        reply.pop("rateLimitsByLimitId")
        rpc = FakeRpc(usage_replies=[reply])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc, pool="codex")
        self.assertEqual(result["five_used"], None)
        self.assertEqual(result["state"], "unknown")

    def test_invalid_rate_limit_type_is_unknown_not_blocked(self):
        rpc = FakeRpc(usage_replies=[usage_reply(rateLimitReachedType=17)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["retry_at"])

    def test_huge_malformed_percentage_returns_unknown_without_raising(self):
        rpc = FakeRpc(usage_replies=[usage_reply(five=10 ** 1000)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["five_used"])

    def test_missing_account_read_keeps_usage_but_state_unknown(self):
        rpc = FakeRpc(account_reply={"account": None}, usage_replies=[usage_reply(five=20)])
        with patch("ccc.quota.time.time", return_value=NOW):
            result = read(rpc)
        self.assertEqual(result["five_used"], 20.0)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["account"])

    def test_rpc_failure_returns_safe_unknown_shape(self):
        rpc = FakeRpc(usage_replies=[RuntimeError("offline")])
        result = read(rpc)
        self.assertEqual(set(result), {"account", "pool", "five_used", "week_used", "five_reset",
                                       "week_reset", "state", "retry_at"})
        self.assertEqual(result["state"], "unknown")

    def test_invalid_pool_returns_unknown_without_rpc(self):
        rpc = FakeRpc(usage_replies=[])
        result = read(rpc, pool=" ")
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(rpc.calls, [])


if __name__ == "__main__":
    unittest.main()


class DispatchQuotaGateTests(unittest.TestCase):
    def test_each_window_and_owner_must_allow_the_final_write(self):
        from ccc.quota import dispatch_available
        owner="account-stable-123"
        self.assertTrue(dispatch_available(usage_reply(five=61,week=42),"codex",owner))
        for payload in (usage_reply(five=100,week=42),usage_reply(five=61,week=100),
                        usage_reply(five=100,week=100),usage_reply(allowed=False),
                        usage_reply(account_id="wrong"),usage_reply(spendControlReached=True),
                        usage_reply(secondary=None),usage_reply(rateLimitReachedType="rate_limit_reached")):
            self.assertFalse(dispatch_available(payload,"codex",owner))
