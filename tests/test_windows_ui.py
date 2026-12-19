import unittest
from unittest.mock import patch
from ccc.windows_ui import aggregate_windows,session_summary,hourly_summary,_range_for,_fmt_tokens
from ccc.engine import Engine
from tests.test_engine import Driver
from ccc.store import Store


class WindowTests(unittest.TestCase):
    def test_token_values_use_compact_display(self):
        self.assertEqual(_fmt_tokens(None), "—")
        self.assertEqual(_fmt_tokens(11991), "1.2万")
        self.assertEqual(_fmt_tokens(1_340_000), "134万")
        self.assertEqual(_fmt_tokens(259_800_000), "2.6亿")

    def test_no_fake_idle_windows(self):
        samples=[dict(five=0,ts=t,five_reset=t+18000) for t in range(10000,11000,60)]
        self.assertFalse(aggregate_windows([],[],samples))

    def test_true_zero_and_rounding(self):
        samples=[dict(five=0,ts=10000,five_reset=28000),dict(five=0,ts=14000,five_reset=27999)]
        row,=aggregate_windows([dict(ts=10001,reset=28000,state="confirmed")],[],samples)
        self.assertEqual(row["five_last"],0)
        self.assertEqual(len(row["samples"]),2)
        self.assertIsNone(row["openings"][0].get("total"))

    def test_no_double_count(self):
        openings=[dict(ts=10,reset=18000,state="confirmed",total=11),dict(ts=20000,reset=None,state="confirmed")]
        usage=[dict(ts=17999,total=30),dict(ts=18000,total=40),dict(ts=36000,total=50)]
        result=aggregate_windows(openings,usage,[dict(ts=19000,five_reset=36000,five=3)])
        self.assertEqual(sum(x["session_total"] for x in result),120)
        self.assertEqual(sum(x["opening_count"] for x in result),2)
        self.assertEqual([x["session_total"] for x in result if x["reset"]],[40,30])

    def test_ambiguous(self):
        samples=[dict(ts=17000,five_reset=end,five=40) for end in (19500,21000)]
        result=aggregate_windows([], [dict(ts=17001,total=345)],samples)
        self.assertEqual(result[-1]["key"],"unaligned_usage")
        self.assertEqual(result[-1]["session_total"],345)

    def test_range(self):
        self.assertEqual(_range_for("近24小时","","",100000),(13600,100001))
        with self.assertRaises(ValueError):
            _range_for("自定义","2026-12-14","2026-12-12")

    def test_hourly(self):
        rows=[dict(ts=1800000000,total=100),dict(ts=1800003600,total=115)]
        self.assertEqual(hourly_summary(rows,[])[0]["change"],15)

    @patch("ccc.windows_ui.time", return_value=1_800_000_000)
    def test_tk_period_switch_selects_newest_and_custom_is_explicit(self,_now):
        from datetime import datetime
        import tkinter as tk
        from tkinter import ttk
        from ccc.windows_ui import build
        from tests.test_appointment_ui import walk,widget_with_text
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: "+str(exc))
        self.addCleanup(root.destroy)
        root.geometry("930x650+80+80")
        now=_now.return_value
        class Source:
            def usages(self,_since):
                return []
            usage_rows=usages
            def history(self,since):
                return [{"ts":now-d,"five":4,"week":2,"five_reset":now-d+1800}
                        for d in (86000,63000,45000,26000,1000) if now-d>=since]
            def openings(self,_since):
                return []
        refresh=build(root,Source())
        root.update()
        refresh()
        root.update()
        tree=next(w for w in walk(root) if isinstance(w,ttk.Treeview) and "start" in w["columns"])
        newest=tree.get_children()[0]
        older=tree.get_children()[-2]
        tree.selection_set(older)
        root.update()
        self.assertEqual(tree.selection(),(older,))
        box=next(w for w in walk(root) if isinstance(w,ttk.Combobox) and "自定义" in w.cget("values"))
        box.set("近30天")
        box.event_generate("<<ComboboxSelected>>")
        root.update()
        self.assertEqual(tree.selection(),(newest,))
        all_rows=tree.get_children()
        box.set("自定义")
        box.event_generate("<<ComboboxSelected>>")
        root.update()
        for entry in [w for w in walk(root) if isinstance(w,ttk.Entry) and not isinstance(w,ttk.Combobox)]:
            entry.delete(0,"end")
            entry.insert(0,datetime.fromtimestamp(now).strftime("%Y-%m-%d"))
        refresh()
        root.update()
        self.assertEqual(tree.get_children(),all_rows)
        widget_with_text(root,"应用").invoke()
        root.update()
        self.assertLess(len(tree.get_children()),len(all_rows))
        self.assertEqual(tree.selection(),(newest,))

    def test_real_scheduler_flow(self):
        store=Store(":memory:")
        self.addCleanup(store.close)
        now=1800000000
        d=Driver()
        d.state="idle"
        d.pulse_model="gpt-6-luna"
        d.token_total=lambda thread,turn:350
        def read(rpc,pool):
            rpc.call("account/rateLimits/read")
            return dict(account="a",pool=pool,state=d.state,five_reset=1800018000,five_used=0,week_used=12)
        d.read=read
        store.set(timer=True,account="a")
        engine=Engine(store,d,d,d,lambda:now)
        clock=patch("ccc.store.time.time",side_effect=lambda:now)
        clock.start()
        self.addCleanup(clock.stop)
        engine.schedule(d)
        self.assertEqual(store.openings()[0]["state"],"pending")
        d.state="active"
        now+=35
        engine.schedule(d)
        row,=store.openings()
        self.assertEqual((row["reset"],row["state"],row["total"],row["model"]),(1800018000,"confirmed",350,d.pulse_model))
        self.assertEqual(d.anchors,1)
