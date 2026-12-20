import sqlite3
import tempfile
import unittest
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from ccc import account_index
from ccc.account_loader import AccountLoader
from ccc.account_stats import combine_usage
from ccc.store import Store


def account_key(value):
    return sha256(value.encode()).hexdigest()[:16]


def turn(total=12):
    return dict(input_tokens=10, cached_input_tokens=3, output_tokens=2,
                reasoning_output_tokens=0, total_tokens=total, completed_at=1770000000)


class TestUsageOwnerRetention(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.home = self.root / "codex"
        self.home.mkdir()
        self.db_path = self.root / "ccc.sqlite3"
        self.index_path = self.home / "state_5.sqlite"

    def add_index(self, *pairs):
        with closing(sqlite3.connect(self.index_path)) as db, db:
            db.execute("create table threads(id text,creator_account_id text)")
            db.executemany("insert into threads values(?,?)", pairs)

    def current_view(self, store):
        home = self.home

        class LocalIndex:
            def read_confirmed_owners(self):
                return account_index.read_confirmed_owners(home)

            def read_extras(self):
                return account_index.read_extras(home)

        loader = AccountLoader(index=LocalIndex(), remember_owners=store.remember_usage_owners)
        loader._refresh()
        owners, extras, _, _ = loader.snapshot()
        return {r["thread_id"]: (r["account_key"], r["total"])
                for r in combine_usage(store.usage_rows(), owners, extras)}

    def test_existing_usage_keeps_verified_account_after_index_loss_and_restart(self):
        self.add_index(("thread-a", "alice"), ("thread-b", None), ("thread-without-usage", "bob"))
        with closing(Store(self.db_path)) as store:
            store.record_batch("thread-a", "model", "ordinary", {"turn-a": turn()})
            store.record_batch("thread-b", "model", "ordinary", {"turn-b": turn()})
            store.set(account=account_key("bob"))
            expected = {"thread-a": (account_key("alice"), 12), "thread-b": ("", 12)}
            self.assertEqual(self.current_view(store), expected)
            self.assertEqual(list(map(tuple, store.db.execute("select * from usage_owners"))),
                             [("thread-a", account_key("alice"))])
        self.index_path.rename(self.root / "old-index.sqlite")
        with closing(Store(self.db_path)) as restarted:
            self.assertEqual(self.current_view(restarted), expected)

    def test_conflicting_live_owner_wins_but_offline_never_guesses(self):
        self.add_index(("thread-a", "bob"))
        with closing(Store(self.db_path)) as store:
            store.record_batch("thread-a", "model", "ordinary", {"turn-a": turn()},
                               verified_owner="alice")
            self.assertEqual(self.current_view(store), {"thread-a": (account_key("bob"), 12)})
        self.index_path.rename(self.root / "conflicting-index.sqlite")
        with closing(Store(self.db_path)) as restarted:
            self.assertEqual(self.current_view(restarted), {"thread-a": ("", 12)})
            restarted.record_batch("thread-a", "model", "ordinary", {"turn-a": turn()},
                                   verified_owner="alice")
            self.assertEqual(self.current_view(restarted), {"thread-a": ("", 12)})

    def test_collection_without_view_persists_only_real_attribution(self):
        with closing(Store(self.db_path)) as store:
            store.record_batch("thread-a", "model", "ordinary", {"turn-a": turn()},
                               verified_owner="alice")
            store.record_batch("thread-b", "model", "ordinary", {"turn-a": turn()},
                               verified_owner="bob")
        with closing(Store(self.db_path)) as restarted:
            self.assertEqual(self.current_view(restarted), {"thread-a": (account_key("alice"), 12)})

    def test_ambiguous_uuid_aliases_never_resolve_to_an_account(self):
        thread_id = "a2345678-0000-4000-8000-111111111111"
        self.add_index((thread_id, "alice"), (thread_id.upper(), "bob"))
        with closing(Store(self.db_path)) as store:
            store.record_batch(thread_id, "model", "ordinary", {"turn-a": turn()},
                               verified_owner="alice")
            self.assertEqual(self.current_view(store), {thread_id: ("", 12)})
        self.index_path.rename(self.root / "ambiguous-index.sqlite")
        with closing(Store(self.db_path)) as restarted:
            self.assertEqual(self.current_view(restarted), {thread_id: ("", 12)})


if __name__ == "__main__":
    unittest.main()
