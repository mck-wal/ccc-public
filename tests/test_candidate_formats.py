import json
import tempfile
import unittest
from pathlib import Path
from ccc.detect import candidate


class CandidateFormats(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file=Path(tmp.name)/"data.jsonl"
        self.now=1800000000

    def check(self,error,*,network=None,last=None):
        row=dict(type="event_msg",payload=dict(type="task_complete",completed_at=self.now,turn_id="x",error=error))
        items=[row,last] if last else [row]
        self.file.write_text("".join(json.dumps(item)+"\n" for item in items))
        return candidate(self.file,self.now-1,network,details=True)

    def test_distinct_error_shapes(self):
        for error in ({"codexErrorInfo":"usageLimitExceeded"},
                      {"codex_error_info":{"usage_limit_exceeded":{}}},
                      {"codexErrorInfo":{"type":"usageLimitExceeded"}}):
            self.assertEqual(self.check(error),("x",self.now+60,False))

    def test_no_text_or_conflicting_error_or_spend_limits(self):
        for error in ({"message":"usageLimitExceeded"},{"codex_error_info":"project_spend_limit_exceeded"},
                      {"codexErrorInfo":"usageLimitExceeded","codex_error_info":"unauthorized"},
                      {"codexErrorInfo":{"usageLimitExceeded":{},"unauthorized":{}}},"usage_limit_exceeded"):
            self.assertIsNone(self.check(error,network=self.now-10))

    def test_new_user_message_or_action_prevents_stale_resume(self):
        for last in (dict(type="response_item",payload=dict(type="message",role="user")),
                     dict(type="event_msg",payload=dict(type="turn_aborted"))):
            self.assertIsNone(self.check({"codexErrorInfo":"usageLimitExceeded"},last=last))

    def test_network_opt_in(self):
        error={"codex_error_info":{"http_connection_failed":{}}}
        self.assertIsNone(self.check(error))
        self.assertEqual(self.check(error,network=self.now-1),("x",self.now+60,True))
        self.assertIsNone(self.check(error,network=self.now+1))

    def test_quota_schedule_uses_later_reset_without_single_window_override(self):
        events = [
            dict(type="token_count", rate_limits={"limit_id":"codex",
                "primary":{"used_percent":100,"resets_at":self.now+100},
                "secondary":{"used_percent":100,"resets_at":self.now+800}}),
            dict(type="task_complete",completed_at=self.now,turn_id="x",
                error={"codexErrorInfo":"usageLimitExceeded"}),
        ]
        self.file.write_text("".join(json.dumps(dict(type="event_msg",payload=row))+"\n" for row in events))
        self.assertEqual(candidate(self.file,self.now-1,include_window=True),
                         ("x",self.now+800,False,"both",self.now+60))

    def test_single_weekly_limit_is_distinct_from_unavailable_evidence(self):
        ending = dict(type="task_complete",completed_at=self.now,turn_id="x",
                      error={"codexErrorInfo":"usageLimitExceeded"})
        for used, reset, due, window in (
            (100,self.now+300,self.now+300,"week"),
            (100,self.now-5,self.now+60,None),
            (float("inf"),self.now+300,self.now+60,None),
        ):
            snapshot=dict(type="token_count",rate_limits={"limit_id":"codex",
                          "secondary":{"used_percent":used,"resets_at":reset}})
            self.file.write_text("".join(json.dumps(dict(type="event_msg",payload=row))+"\n"
                                        for row in (snapshot,ending)))
            self.assertEqual(candidate(self.file,self.now-1,include_window=True),
                             ("x",due,False,window,self.now+60))
