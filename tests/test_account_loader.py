import threading
import time
import unittest

from ccc.account_loader import AccountLoader


class FakeIndex:
    def __init__(self):
        self.owners_calls = 0
        self.extras_calls = 0
        self.owners_value = {"thread-a": "a" * 16}
        self.extras_value = [{"account_key": "b" * 16, "total": 7}]
        self.owners_error = None
        self.extras_error = None
        self.extras_entered = threading.Event()
        self.extras_release = threading.Event()
        self.block_extras = False

    def read_owners(self):
        self.owners_calls += 1
        if self.owners_error:
            raise self.owners_error
        return self.owners_value

    def read_extras(self):
        self.extras_calls += 1
        self.extras_entered.set()
        if self.block_extras:
            self.extras_release.wait(3)
        if self.extras_error:
            raise self.extras_error
        return self.extras_value


class AccountLoaderTests(unittest.TestCase):
    def wait_for(self, predicate, timeout=2):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.005)
        return predicate()

    def test_snapshot_waits_for_slow_extras_and_requests_coalesce(self):
        fake = FakeIndex()
        fake.block_extras = True
        loader = AccountLoader(index=fake, refresh_interval=60)
        try:
            start = time.monotonic()
            loader.request()
            self.assertLess(time.monotonic() - start, 0.2)
            self.assertTrue(fake.extras_entered.wait(1))
            owners, extras, loading, version = loader.snapshot()
            self.assertIsNone(owners)
            self.assertEqual(extras, [])
            self.assertTrue(loading)
            self.assertEqual(version, 0)
            for _ in range(20):
                loader.request()
            self.assertEqual(fake.owners_calls, 1)
            self.assertEqual(fake.extras_calls, 1)
        finally:
            fake.extras_release.set()
            self.assertTrue(self.wait_for(lambda: not loader.snapshot()[2]))
            loader.close()
        owners, extras, loading, version2 = loader.snapshot()
        self.assertEqual(owners, fake.owners_value)
        self.assertEqual(extras, fake.extras_value)
        self.assertFalse(loading)
        self.assertGreater(version2, version)
        # Mutating a returned snapshot cannot mutate the internal cache.
        owners.clear()
        extras[0].clear()
        self.assertEqual(loader.snapshot()[0], fake.owners_value)
        self.assertEqual(loader.snapshot()[1], fake.extras_value)

    def test_failures_preserve_previous_cache_and_close_is_nonblocking(self):
        fake = FakeIndex()
        loader = AccountLoader(index=fake, refresh_interval=0)
        loader.request()
        self.assertTrue(self.wait_for(lambda: not loader.snapshot()[2]))
        previous = loader.snapshot()

        fake.owners_error = RuntimeError("owners unavailable")
        fake.extras_error = RuntimeError("extras unavailable")
        fake.block_extras = True
        fake.extras_entered.clear()
        loader.request()
        self.assertTrue(fake.extras_entered.wait(1))
        self.assertEqual(loader.snapshot()[0], previous[0])
        self.assertEqual(loader.snapshot()[1], previous[1])
        start = time.monotonic()
        loader.close()
        self.assertLess(time.monotonic() - start, 0.2)
        fake.extras_release.set()
        self.assertTrue(self.wait_for(lambda: not loader.snapshot()[2]))
        self.assertEqual(loader.snapshot()[0], previous[0])
        self.assertEqual(loader.snapshot()[1], previous[1])
        loader.request()
        self.assertEqual(fake.owners_calls, 2)

    def test_default_cache_interval_suppresses_redundant_refresh(self):
        fake = FakeIndex()
        loader = AccountLoader(index=fake)
        try:
            loader.request()
            self.assertTrue(self.wait_for(lambda: not loader.snapshot()[2]))
            loader.request()
            time.sleep(0.02)
            self.assertEqual(fake.owners_calls, 1)
            self.assertEqual(fake.extras_calls, 1)
        finally:
            loader.close()


if __name__ == "__main__":
    unittest.main()
