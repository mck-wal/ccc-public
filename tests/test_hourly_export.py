import csv
import json
from datetime import datetime
import tempfile
import unittest
from pathlib import Path
from ccc.store import Store
from ccc.usage_csv import export
from ccc.hourly import hours
from ccc.turn_usage import delta


class UsageAudit(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)
        self.db=Store(self.path/"db")
        self.addCleanup(self.db.close)
        self.ts=int(datetime(2026,12,11,10,0).timestamp())
        self.job=dict(title="hidden-title",model="gpt-6.2-sol",turn_id="hidden-turn",thread_id="hidden-thread",
                      role="本机",ts=self.ts)
        self.tokens=dict(input_tokens=40,cached_input_tokens=20,output_tokens=10,
                         reasoning_output_tokens=1,total_tokens=50)

    def trace(self,**timing):
        path=self.path/"trace.jsonl"
        events=[dict(type="task_started",turn_id="turn"),dict(type="token_count",info={"total_token_usage":self.tokens}),
                dict(type="task_complete",turn_id="turn",last_agent_message="private",**timing)]
        path.write_text("".join(json.dumps({"type":"event_msg","payload":p})+"\n" for p in events))
        return delta(path,"turn")

    def test_timing_and_cutoff(self):
        data=self.trace(duration_ms=8000,time_to_first_token_ms=245,completed_at=self.ts+15)
        self.db.record_usage(self.job,data)
        self.db.record_usage(self.job,data)
        row,=self.db.usage_rows(self.ts+15)
        self.assertEqual((row["duration_ms"],row["first_ms"],row["total"]),(8000,245,50))
        self.assertEqual(self.db.usage_rows(self.ts+16),[])
        self.assertNotIn("private",repr(row))

    def test_corrupt_timing_does_not_invalidate_counts(self):
        for ms,first in ((True,-2),(None,"1"),(3,5)):
            data=self.trace(duration_ms=ms,time_to_first_token_ms=first)
            self.assertNotIn("first_ms",data)
            self.assertEqual(data["total_tokens"],50)

    def test_samples_and_turns_aggregate_independently(self):
        rows=[dict(ts=self.ts+99,total=20,first_ms=None,duration_ms=None),
              dict(ts=self.ts,total=30,first_ms=100,duration_ms=1230)]
        hist=[dict(ts=self.ts+3599,five=0,week=10),dict(ts=self.ts,five=98,week=50),
              dict(ts=self.ts+3600,five=1,week=12)]
        latest,earlier=hours(rows,hist)
        self.assertEqual((latest["count"],latest["samples"],latest["five"]),(0,1,"99%"))
        self.assertEqual((earlier["count"],earlier["total"],earlier["samples"]),(2,50,2))
        self.assertEqual(earlier["five"],"2% → 100%")
        self.assertEqual(earlier["duration_ms"],1230)
        self.assertEqual(earlier["first_ms"],100)
        self.assertEqual(hours(rows,[])[0]["week"],"—")

    def test_safe_export(self):
        self.db.record_usage({**self.job,"role":"  =DANGER()","model":"\t@danger"},self.tokens)
        path=self.path/"test.csv"
        rows=self.db.usage_rows()
        hist=[dict(ts=self.ts-10,five=88,week=35,five_reset=None,week_reset=None)]
        self.assertEqual(export(path,rows,hist),2)
        data=path.read_text(encoding="utf-8-sig")
        self.assertNotIn("hidden",data)
        a,b,c=list(csv.reader(data.splitlines()))
        self.assertEqual(len(a),len(b))
        self.assertEqual(len(a),len(c))
        self.assertIn("额度","".join(b))
        self.assertFalse(any(x.lstrip().startswith(("=","@","+","-")) for x in c))
        with self.assertRaises(FileExistsError):
            export(path,[],[])
        self.assertEqual(data,path.read_text(encoding="utf-8-sig"))

    def test_export_does_not_truncate_history(self):
        history=[dict(ts=self.ts+i,five=88,week=10) for i in range(100)]
        self.assertEqual(export(self.path/"all.csv",[],history),100)

    def test_measured_token_status_survives_dashboard_csv_and_is_blank_for_quota(self):
        from ccc.cards_ui import _raw_csv_usage_rows
        base = dict(ts=self.ts, model="unknown", input=100, cached=90,
                    output=7, reasoning=4, total=107, title="private prompt")
        rows = [dict(base, usage_status=s) for s in ("completed", "failed", "aborted", "=BAD()")]
        rows.append(base)
        path = self.path/"outcomes.csv"
        self.assertEqual(export(path, _raw_csv_usage_rows(rows), [dict(ts=self.ts+1)]), 6)
        with path.open(encoding="utf-8-sig", newline="") as f:
            records = list(csv.DictReader(f))
        self.assertEqual([r["轮次状态"] for r in records],
                         ["已完成", "失败", "已中断", "状态未知", "状态未知", ""])
        self.assertEqual([r["总计 Token"] for r in records[:-1]], ["107"]*5)
        self.assertNotIn("private prompt", path.read_text(encoding="utf-8-sig"))
