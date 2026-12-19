import unittest, json, sqlite3, tempfile, time
from pathlib import Path
from unittest.mock import MagicMock,patch
from ccc import usage_ui, trend
from ccc.store import Store
from ccc.aggregate import summarize
from ccc.detect import Watch

def usage(n):
    return dict(input_tokens=n-10,output_tokens=10,total_tokens=n,
                cached_input_tokens=5,reasoning_output_tokens=2)

class Metrics(unittest.TestCase):
    def setUp(self):
        self.db=Store(':memory:')
        self.addCleanup(self.db.close)
    def test_distinct_threads(self):
        for t in ('a','b','b'):
            self.db.record_usage(dict(thread_id=t,turn_id=t,title='Same',model='m'),usage(20))
        rows=self.db.usage_rows()
        self.assertEqual(len(summarize(rows,'thread')),2)
        for key in ['model','role','day']:
            self.assertEqual(summarize(rows,key)[0]['total'],40)
    def test_history(self):
        q=dict(five_used=4,week_used=10)
        self.db.sample(q,100)
        self.db.sample(dict(q,five_used=None),200)
        self.db.sample(q,300)
        self.assertEqual(len(self.db.history(0)),2)
        self.db.sample(q,90*86400+101)
        self.assertEqual([r["ts"] for r in self.db.history(0)],[100,300,90*86400+101])
    def test_outcomes(self):
        self.db.set(account='demo')
        for n in range(2):
            j=self.db.add('x','',str(Path.cwd()),'m','high',thread_id=str(n),turn_id='old')
            self.db.change(j,'wait',state='sending')
            if n:
                self.db.change(j,'sending',state='running',turn_id='next')
                self.db.change(j,'running',state='done')
            else:
                self.db.change(j,'sending',state='check')
        self.assertEqual(self.db.recoveries(0),{'轮次结束':1,'发送前阻断':1})
    def test_agent_scan(self):
        with tempfile.TemporaryDirectory() as temp:
            home=Path(temp)
            f=home/'sessions'/'rollout-demo.jsonl'
            f.parent.mkdir()
            now=int(time.time())
            lines=[]
            for i,total in enumerate((50,80)):
                for event in [dict(type='task_started',turn_id=str(i)),
                              dict(type='token_count',info=dict(total_token_usage=usage(total))),
                              dict(type='task_complete',turn_id=str(i),completed_at=now)]:
                    lines.append(json.dumps(dict(type='event_msg',payload=event)))
            f.write_text('\n'.join(lines))
            con=sqlite3.connect(home/'state_5.sqlite')
            con.execute('create table threads(id,thread_source,updated_at_ms,rollout_path,model,creator_account_id,updated_at)')
            con.execute('insert into threads values(?,?,?,?,?,?,?)',('demo','subagent',now*1000,str(f),'m','mine',now))
            con.commit()
            con.close()
            Watch(home).agents(self.db,'other')
            self.assertFalse(self.db.usage_rows())
            for _ in range(2):
                Watch(home).agents(self.db,'mine')
            self.assertEqual(sorted(r['total'] for r in self.db.usage_rows()),[30,50])
    def test_charts_without_windows(self):
        canvas=MagicMock()
        canvas.winfo_width.return_value=800
        canvas.winfo_height.return_value=150
        for points in ([],[('t',0,0)],[('s',0,0),('t',99,87)]):
            for mode in [True,False]:
                trend.draw(canvas,points,mode)
        self.assertEqual(canvas.delete.call_count,6)
    def test_views_without_windows(self):
        self.db.record_usage(dict(thread_id='a',turn_id='t',title='demo',model='m'),usage(20))
        with patch.object(usage_ui,'tk') as tk,patch.object(usage_ui,'ttk'):
            mode,span=MagicMock(),MagicMock()
            span.get.return_value='全部'
            tk.StringVar.side_effect=[mode,span,MagicMock(),MagicMock(),MagicMock()]
            mode.get.return_value='模型汇总'
            refresh=usage_ui.build(MagicMock(),self.db)
            for name in ('会话汇总','代理来源','每日明细','轮次明细','Token 趋势','剩余额度','续作结果'):
                mode.get.return_value=name
                refresh()
