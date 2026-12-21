from unittest import TestCase
from ccc.quota_chart import series, series_detail, quota_facts, remaining, fmt, thin, bounds
from ccc.store import Store


def sample(ts,used,reset,week=30,week_reset=800000):
    return dict(ts=ts,five=used,week=week,five_reset=reset,week_reset=week_reset)


class QuotaChartTests(TestCase):
    def test_remaining(self):
        self.assertEqual([fmt(remaining(v)) for v in (0,2.5,100,None,False,-1,120,float("nan"))],
                         ["100%","97.5%","0%","—","—","—","—","—"])

    def test_reset_lines_are_independent(self):
        rows=[sample(100,94,150),sample(170,3,18150,31)]
        five,markers=series(rows,"five")
        week,other=series(rows,"week")
        self.assertEqual(markers,[150])
        self.assertEqual(other,[])
        self.assertEqual(five[0],[(100,6),(150,6),(150,97),(170,97)])
        self.assertEqual(week[0],[(100,70),(170,69)])

    def test_week_reset(self):
        rows=[sample(100,20,500,94,150),sample(170,23,500,1,604950)]
        self.assertEqual(series(rows,"week")[1],[150])
        self.assertEqual(series(rows,"five")[1],[])

    def test_missing_interval_is_not_interpolated(self):
        rows=[sample(100,60,500),sample(1100,2,18000)]
        self.assertEqual(series(rows,"five"),([[(100,40)],[(1100,98)]],[]))

    def test_early_reset(self):
        rows=[sample(100,80,1100),sample(130,0,18130),sample(175,0,18175)]
        self.assertEqual(series(rows,"five")[1],[130])

    def test_scroll_bounds(self):
        self.assertEqual(bounds(0,100,25),(75,100))
        self.assertEqual(bounds(0,100,25,30),(5,30))
        self.assertEqual(bounds(0,100,25,-100),(0,25))
        self.assertEqual(bounds(0,100,25,1000),(75,100))
        self.assertEqual(bounds(0,100,0),(0,100))
        self.assertEqual(bounds(5,5,25),(5,6))

    def test_no_reset_from_a_clock_change_alone_or_noncontinuous_evidence(self):
        for rows in (
            [sample(100,80,150),sample(160,82,18160)],
            [sample(100,0,150),sample(160,0,18160)],
            [sample(100,80,150),sample(460,0,18460)],
            [sample(100,80,150),sample(130,None,None),sample(160,0,18160)],
            [sample(100,80,150),dict(sample(160,0,18160),account_key="other")],
            [sample(100,80,150),sample(160,0,159)],
            [sample(100,80,150),sample(160,1,151)],
            [sample(100,80,250),sample(160,1,18160)],
        ):
            with self.subTest(rows=rows):
                self.assertEqual(series_detail(rows,"five")[1],[])

    def test_reset_details_distinguish_reported_boundary_from_first_observed_recovery(self):
        rows=[sample(100,84,150,97,300),sample(175,1,18175,0,604975)]
        five=series_detail(rows,"five")[1][0]
        week=series_detail(rows,"week")[1][0]
        self.assertEqual((five.when,five.observed,five.before,five.after,five.early),(150,175,16,99,False))
        self.assertEqual((week.when,week.observed,week.early),(175,175,True))
        self.assertIn("16% → 99%（+83",five.label())
        self.assertIn("首次观察到恢复",week.label())

    def test_deadlines_are_not_fabricated_from_missing_or_idle_limits(self):
        self.assertIn("已满额",quota_facts(sample(100,0,18100),"five"))
        for limit in (None,True,99,10**99,float("nan"),"150"):
            self.assertIn("未确认",quota_facts(sample(100,10,limit),"five"))
        self.assertIn("预计重置",quota_facts(sample(100,10,150),"five"))
        self.assertEqual(quota_facts(sample(100,None,150),"five"),"未记录")

    def test_downsampling_retains_extremes(self):
        points=[(i,50) for i in range(1500)]
        points[40:42]=[(40,0),(41,100)]
        result=thin(points,50)
        self.assertIn((40,0),result)
        self.assertIn((41,100),result)
        self.assertLess(len(result),300)

    def test_tk_time_zoom_starts_latest_and_refresh_respects_manual_browsing(self):
        import tkinter as tk
        from tkinter import ttk
        from ccc.quota_chart import History
        try:
            root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest("No graphics display: "+str(exc))
        self.addCleanup(root.destroy)
        root.geometry("850x470+80+80")
        history=History(root)
        first=1_800_000_000
        rows=[sample(first+i*3600,44,first+(i+3)*3600) for i in range(80)]
        history.set_rows(rows)
        root.update()
        self.assertEqual(history.view()[1],rows[-1]["ts"])
        old=rows[53]["ts"]
        history.seek(old)
        root.update()
        self.assertEqual(history.view()[1],old)
        rows=rows+[sample(first+80*3600,44,first+83*3600)]
        history.set_rows(rows)
        root.update()
        self.assertEqual(history.view()[1],old)
        zoom=next(w for child in root.winfo_children() for w in child.winfo_children()
                  if isinstance(w,ttk.Combobox))
        zoom.set("7 天")
        zoom.event_generate("<<ComboboxSelected>>")
        root.update()
        self.assertEqual(history.view()[1],rows[-1]["ts"])
        history.set_rows(rows+[sample(first+81*3600,43,first+83*3600)])
        root.update()
        self.assertEqual(history.view()[1],first+81*3600)
        history.set_rows([])
        root.update()
        texts=[history.plot.itemcget(i,"text") for i in history.plot.find_all() if history.plot.type(i)=="text"]
        self.assertEqual(texts,["这一时段没有额度记录"])

    def test_old_samples_preserved(self):
        db=Store(":memory:")
        self.addCleanup(db.close)
        for t in (10,91*86400,366*86400):
            db.sample(dict(five_used=25,week_used=5),t)
        self.assertEqual(len(db.history(0)),3)
