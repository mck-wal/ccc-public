import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from ccc.detect import Watch
from ccc.store import Store


class OfficialQuotaGapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.thread_id = "thread-official-quota-gap"
        self.rollout = self.sessions / ("rollout-" + self.thread_id + ".jsonl")
        self.base = int(time.time())
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.set(since=self.base - 120, account="acct", recovery=True)
        self.watch = Watch(self.root)
        self.latest = None
        self._write_index()

    def _write_index(self):
        db = sqlite3.connect(self.root / "state_5.sqlite")
        db.execute("""create table threads(id,rollout_path,cwd,model,reasoning_effort,
            updated_at_ms,name,archived,source,model_provider,creator_account_id,updated_at,thread_source)""")
        db.execute("insert into threads values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.thread_id, str(self.rollout), str(self.root), "gpt-6.2-sol", "high",
             (self.base + 10) * 1000, "recent", 0, "vscode", "openai", "own",
             self.base + 10, "user"))
        db.commit()
        db.close()

    def _local_log(self, *, old_quota=False, newer_user_action=False):
        events = []
        if old_quota:
            events.append({"type": "event_msg", "payload": {
                "type": "task_complete", "completed_at": self.base - 20,
                "turn_id": "old-1", "error": {"codex_error_info": "usage_limit_exceeded"}}})
        if newer_user_action:
            events.append({"type": "event_msg", "payload": {
                "type": "task_started", "turn_id": "new-local-turn"}})
        self.rollout.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")

    def _rpc_factory(self):
        latest = self.latest
        thread_id = self.thread_id
        root = self.root

        class Rpc:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def call(self, method, params):
                if method == "thread/read":
                    return {"thread": {"id": thread_id, "cwd": str(root),
                        "model": "gpt-6.2-sol", "modelProvider": "openai"}}
                if method == "thread/turns/list":
                    return {"data": [latest] if latest is not None else []}
                raise AssertionError(method)

        return Rpc

    def _scan(self):
        self.watch.scan(self.store, "own", "acct", rpc_factory=self._rpc_factory(), now=self.base + 100)

    def test_old_local_turn_plus_new_official_quota_failure_is_recovered(self):
        self._local_log(old_quota=True, newer_user_action=True)
        self.latest = {"id": "official-new-turn", "status": "failed",
                       "error": {"codexErrorInfo": "usageLimitExceeded"}}
        self._scan()
        self.assertEqual([(job["thread_id"], job["turn_id"]) for job in self.store.jobs()],
                         [(self.thread_id, "official-new-turn")])

    def test_newer_completed_user_action_blocks_old_quota_failure(self):
        self._local_log(old_quota=True, newer_user_action=True)
        self.latest = {"id": "manual-turn", "status": "completed", "error": None}
        self._scan()
        self.assertEqual(self.store.jobs(), [])

    def test_newer_running_turn_blocks_old_quota_failure(self):
        self._local_log(old_quota=True, newer_user_action=True)
        self.latest = {"id": "running-turn", "status": "inProgress", "error": None}
        self._scan()
        self.assertEqual(self.store.jobs(), [])

    def test_network_failure_is_not_reclassified_as_quota(self):
        self._local_log(old_quota=True, newer_user_action=True)
        self.latest = {"id": "network-turn", "status": "failed",
                       "error": {"codexErrorInfo": "responseStreamDisconnected"}}
        self._scan()
        self.assertEqual(self.store.jobs(), [])

    def test_cancelled_old_quota_failure_is_not_requeued(self):
        self._local_log(old_quota=True)
        self.latest = {"id": "old-1", "status": "failed",
                       "error": {"codexErrorInfo": "usageLimitExceeded"}}
        self._scan()
        jobs = self.store.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertTrue(self.store.action(jobs[0]["id"], "cancel"))
        self._scan()
        jobs = self.store.jobs()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["state"], "cancel")


    def test_newer_local_user_action_does_not_requeue_old_official_quota_failure(self):
        self._local_log(old_quota=True, newer_user_action=True)
        self.latest = {"id": "old-1", "status": "failed",
                       "error": {"codexErrorInfo": "usageLimitExceeded"}}
        self._scan()
        self.assertEqual(self.store.jobs(), [])
if __name__ == "__main__":
    unittest.main()

