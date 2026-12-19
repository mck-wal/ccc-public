import unittest
from tests import test_engine as base


class Limits:
    def __init__(self, state):
        self.state = state

    def read(self, rpc, pool):
        rpc.call("account/rateLimits/read", {})
        rpc.call("account/rateLimits/read", {})
        return dict(account="a", pool=pool, state=self.state)


class ProbeIdentityTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def probe_with_accounts(self, accounts, state):
        self.r.read = Limits(state).read
        identities = iter(accounts)
        self.r.call = lambda *args: {"accountId": next(identities)}
        return self.e.probe(self.r)

    def test_account_change_raises_and_keeps_unknown_quota(self):
        with self.assertRaises(PermissionError):
            self.probe_with_accounts(("owner", "other"), "unknown")
        self.assertIsNone(self.e.owner)
        self.assertEqual(self.db.get("quota")["state"], "unknown")
        self.assertFalse(self.r.sent)

    def test_same_account_twice_is_allowed(self):
        self.probe_with_accounts(("owner", "owner"), "active")
        self.assertEqual(self.e.owner,"owner")
