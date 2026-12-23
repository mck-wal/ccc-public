"""Native ladder UI regression tests; live Tk tests require a display.
Tests using mocks validate controls and draw operations, not pixels or OS rendering.
"""
import queue
from types import SimpleNamespace as N
import tkinter as tk
from unittest import TestCase, mock
from ccc.model_ladder_ui import ModelLadder, numeric, format_value, local_clock, ranked_rows, toggle, clipped, _fetch_worker
from ccc.model_ladder import load_cached


class LadderLogicTests(TestCase):
    def test_format_exact_zero_and_indices_above_100(self):
        self.assertEqual(format_value(0,"%"),"0%")
        self.assertEqual(format_value(100,"%",2),"100%")
        self.assertEqual(format_value(177.39,"",2),"177.39")
        self.assertEqual(format_value(None,"$"),"未提供")
        for v in (False,float('nan'),float('inf'),"x"):
            self.assertIsNone(numeric(v))

    def test_date_separate_local_clock(self):
        self.assertEqual(local_clock('2026-12-01'),'2026-12-01')
        self.assertEqual(local_clock('bad'),'未提供')
        self.assertRegex(local_clock('2026-12-01T13:07:00Z'),'上午|下午')

    def test_filter_real_provider_and_full_config(self):
        snap=load_cached("epoch_gpqa")
        rows=ranked_rows(snap['rows'],provider="OpenAI",query="max")
        self.assertGreater(len(rows),0)
        self.assertTrue(all(r['provider']=="OpenAI" for r in rows))
        self.assertEqual([r["score"] for r in rows],sorted((r['score'] for r in rows),reverse=True))

    def test_unknown_sorted_last_and_exact_ties_keep_identity(self):
        rows=[dict(model=k,score=x,id=k) for k,x in [('Z',None),('Y',0),('B',71),('A',71)]]
        self.assertEqual([r['id'] for r in ranked_rows(rows)],['A','B','Y','Z'])

    def test_select_two_only(self):
        self.assertEqual(toggle(['a','b'],'c'),['a','b'])
        self.assertEqual(toggle(['a','b'],'b'),['a'])
        self.assertEqual(toggle(['a'],'c'),['a','c'])

    def test_clip_full_exact_name_only_if_fits(self):
        self.assertEqual(clipped('hello world',7,len),'hello …')
        self.assertEqual(clipped('abc',3,len),'abc')

    def test_fetch_threads_only_emit_data_not_tk(self):
        q=queue.Queue()
        _fetch_worker(lambda **_:{"rows":[{"id":"x"}]},"epoch_gpqa",q)
        self.assertTrue(q.get_nowait()[2])
        _fetch_worker(lambda **_:{"rows":[]},"epoch_gpqa",q)
        self.assertEqual(q.get_nowait(),('epoch_gpqa',None,False))

    def test_stale_snapshot_on_failure_no_global_lock_stuck(self):
        old={"rows":[{"score":10}]}
        p=N(pending={'a'},source='b',mail=queue.Queue(),cache={'a':old},
            latest_error={},apply_snapshot=mock.Mock())
        p.mail.put(('a',None,False));ModelLadder.poll(p)
        self.assertFalse(p.pending);self.assertIs(p.cache['a'],old)
        self.assertIn('上次快照',p.latest_error['a'])
        p.apply_snapshot.assert_called_once()

    def test_deduplicate_pending_across_tabs(self):
        p=N(pending={'epoch_gpqa'},source='epoch_eci')
        self.assertIsNone(ModelLadder.fetch(p))

    def test_reload_other_loaded_categories_after_shared_refresh(self):
        new={"rows":[1]};p=N(pending={'x'},source='y',mail=queue.Queue(),cache={'y':{}},
            latest_error={},apply_snapshot=mock.Mock(),api=N(load_cached=lambda source:new))
        p.mail.put(('x',new,True));ModelLadder.poll(p)
        self.assertIs(p.cache['y'],new)

    def test_retained_viewport_paints_only_visible_rows_and_eci_not_clamped(self):
        canvas=mock.Mock();canvas.winfo_height.return_value=400;canvas.winfo_width.return_value=700
        snap=load_cached("epoch_eci");rows=ranked_rows(snap['rows'])
        font=mock.Mock();font.measure.side_effect=lambda s:len(s)*7
        p=N(gridview=canvas,visible=lambda:6,first=0,active=0,selected=[],ranked=rows,
            places=list(range(1,len(rows)+1)),source='epoch_eci',snap=snap,dx=lambda n:n,
            rh=56,bodyfont=font,subfont=font,scroll=mock.Mock())
        ModelLadder.paint(p)
        cells=[k.kwargs.get("text","") for k in canvas.create_text.call_args_list]
        self.assertIn("ECI 指数",cells)
        self.assertIn(format_value(rows[0]['score'],'',2),cells);self.assertFalse(any('%' in t for t in cells))
        self.assertLess(len(cells),65)
        bar=[k.args for k in canvas.create_rectangle.call_args_list if k.kwargs.get('fill')=="#78adff"][0]
        self.assertAlmostEqual((bar[2]-bar[0])/(613-413),rows[0]['score']/snap['axis_max'])

    def test_compare_reports_index_uncertainty_missing_price_and_release_date(self):
        snap=load_cached('epoch_eci')
        w=mock.Mock();w._cells=[[mock.Mock() for _ in range(3)] for _ in range(3)]
        p=N(snap=snap,selected=[r['id'] for r in snap['rows'][:2]])
        ModelLadder.write_details(p,w)
        body=''.join(k.args[1] for k in w.insert.call_args_list)
        self.assertIn('发布日期',body);self.assertIn('来源未提供',body)
        self.assertNotIn('百分点',body);self.assertNotIn('%',body)
        for i,r in enumerate(snap['rows'][:2],1):
            w._cells[1][i].configure.assert_called_with(text=format_value(r['score'],'',2))
            w._cells[2][i].configure.assert_called_once()


class LadderNativeGuiTests(TestCase):
    def setUp(self):
        try:self.root=tk.Tk()
        except tk.TclError as exc:self.skipTest(str(exc))
        self.root.geometry("1080x624")
        from ccc.dashboard import theme
        theme(self.root,1)
        self.panel=ModelLadder(self.root);self.panel.pack(fill="both",expand=True)
        self.root.update()

    def tearDown(self):
        if getattr(self,'root',None):self.root.destroy()

    def test_real_controls_tabs_filter_selection_and_scroll(self):
        p=self.panel;self.assertEqual(p.source,"epoch_eci");self.assertEqual(next(iter(p.tabs)),"综合")
        self.assertGreater(len(p.ranked),0)
        p.tabs["综合"].invoke();self.root.update()
        self.assertEqual(p.source,"epoch_eci");self.assertTrue(p.ranked)
        p.pick(0);p.pick(1);self.assertEqual(len(p.selected),2)
        p.scroll_to("moveto",1.0);self.root.update()
        self.assertGreater(p.first,1)
        p.query.set('impossible-vendor-and-conf-999999');self.root.update()
        self.assertEqual(p.ranked,[])
        p.tabs["写作"].invoke();self.root.update()
        self.assertEqual(p.selected,[]);self.assertFalse(p.fetch_btn.instate(["disabled"]))
        self.assertEqual(p.source,"arena_writing");self.assertGreater(len(p.ranked),100)
        p.tabs["视觉理解"].invoke();self.root.update()
        self.assertEqual(p.source,"arena_vision");self.assertGreater(len(p.ranked),100)
        p.pick(0);self.root.update()
        body=p.details.get("1.0","end")
        self.assertIn("票",body);self.assertIn("Arena 评分",body);self.assertNotIn("得分率",body)
        self.assertIn("公开数据集版本",p.foot.cget("text"))
