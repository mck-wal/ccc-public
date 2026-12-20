"""Usage-table semantics plus native navigation from More Tools."""
import time
import tkinter as tk
from tkinter import ttk
from unittest.mock import patch
import unittest

from ccc import ui, usage_ui
from ccc.store import Store
from tests.test_appointment_ui import walk, widget_with_text


LONG_MODEL = "chatgpt-web/gpt-6.3-astra-extra-long-context-preview-v20261220"


def seed_demo(store):
    now=int(time.time())
    samples=(
        ("gpt-6.3-astra", 349_000_000, "普通对话", "completed"),
        (LONG_MODEL, 134_000_000, "Web 工作对话", "failed"),
        ("gpt-6-luna", 70_160_000, "原生子代理", "aborted"),
        ("gpt-6.2-sol", 10_787_700, "代理创建的对话", "completed"),
        ("chatgpt-web/gpt-5.6-sol-ins", 395_900, "Web 工作对话", "completed"),
        ("gpt-experimental", 44_600, "CCC 托管", "unknown"),
    )
    for index,(model,total,role,status) in enumerate(samples):
        out=max(20,total//50)
        store.record_usage(dict(thread_id=f"fixture-thread-{index:02}",turn_id=f"fixture-{index:02}",
                                title=f"示例对话 {index+1:02}",model=model,role=role),
                           dict(completed_at=now-index,input_tokens=total-out,output_tokens=out,
                                cached_input_tokens=total//3,reasoning_output_tokens=out//8,
                                total_tokens=total,usage_status=status))
    counts={"已启动":4,"轮次结束":3,"再次中断":2,"发送前阻断":1,"提交未确认":1}
    with store.lock,store.db:
        store.db.executemany("insert into restores(ts,turn,outcome) values(?,?,?)",
                             [(now,f"restore-{name}-{i}",name) for name,n in counts.items() for i in range(n)])
    return samples


class PaletteTests(unittest.TestCase):
    def test_meaningful_groups_not_case_or_label_order(self):
        self.assertEqual(usage_ui._model_group(LONG_MODEL),("Web 模型","web"))
        self.assertEqual(usage_ui._model_group("gpt-6.3-ASTRA-extra"),("Astra","astra"))
        self.assertEqual(usage_ui._model_group("gpt-6.2-sol"),("Sol","sol"))
        self.assertEqual(usage_ui._model_group("gpt-6-luna"),("Luna","luna"))
        self.assertEqual(usage_ui._model_group("GPT-6.Solar"),("其他 GPT","other"))
        self.assertEqual(usage_ui._model_group("mylocal-luna"),("其他 / 未标注","other"))

    def test_contrast_between_row_label_and_fill(self):
        def luminance(hexcolor):
            rgb=[int(hexcolor[i:i+2],16)/255 for i in (1,3,5)]
            return sum(w*(x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4)
                       for x,w in zip(rgb,(.2126,.7152,.0722)))
        for name,(fg,bg) in usage_ui._TABLE_TONES.items():
            self.assertGreaterEqual((luminance(fg)+.05)/(luminance(bg)+.05),4.5,msg=name)


class NativeUsageTableTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root=tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.db=Store(":memory:")
        self.addCleanup(self.db.close)
        def cleanup():
            for timer in self.root.tk.call("after","info"):
                self.root.tk.call("after","cancel",timer)
            self.root.destroy()
        self.addCleanup(cleanup)
        self.samples=seed_demo(self.db)
        self.errors=[]
        self.root.report_callback_exception=lambda *exc:self.errors.append(exc)
        ui.build(self.root,self.db,lambda *_:None,lambda:False,lambda _on:None,lambda:None)
        self.root.update()
        widget_with_text(self.root,"更多工具",(tk.Button,ttk.Button)).invoke()
        self.root.update()
        self.mode=next(w for w in walk(self.root) if isinstance(w,ttk.Combobox)
                       and "模型汇总" in w["values"] and w.winfo_viewable())
        self.table=next(w for w in walk(self.root) if isinstance(w,ttk.Treeview)
                        and "family" in w["columns"] and w.winfo_viewable())

    def test_model_order_full_id_totals_and_keyboard_detail(self):
        table=self.table
        rows=table.get_children()
        self.assertEqual(len(rows),len(self.samples))
        self.assertEqual(tuple(table["displaycolumns"])[:4],("title","family","model","total"))
        self.assertEqual([table.set(i,"title") for i in rows],[s[0] for s in self.samples])
        self.assertEqual(table.set(rows[1],"title"),LONG_MODEL)
        self.assertEqual(table.set(rows[1],"family"),"Web 模型")
        self.assertEqual(table.item(rows[0],"tags"),("usage-astra",))
        self.assertEqual(table.item(rows[1],"tags"),("usage-web",))
        self.assertEqual(table.item(rows[4],"tags"),("usage-web",))
        self.assertEqual(str(table.column("total","anchor")),"e")
        self.assertGreaterEqual(table.column("title","width"),215)
        table.selection_set(rows[1])
        table.focus(rows[1])
        self.root.update()
        name=next(w for w in walk(self.root) if type(w) is tk.Label and LONG_MODEL in str(w.cget("text")))
        self.assertTrue(name.winfo_viewable())
        with patch("ccc.usage_ui.messagebox.showinfo") as dialog:
            # Native Tk can generate key events only for the current focus owner.
            # Non-input desktops disallow focus; invoke the actual binding if needed.
            table.focus_force()
            self.root.update()
            table.event_generate("<Return>")
            if not dialog.called:
                script=table.bind("<Return>")
                command=script.partition("[")[2].split(" ",1)[0]
                values={"%K":"Return","%W":str(table)}
                table.tk.call(command,*(values.get(field,"??") for field in table._subst_format))
            self.assertIn(LONG_MODEL,dialog.call_args.args[1])
            self.assertIn("134,000,000",dialog.call_args.args[1])
        self.assertEqual(table.selection(),(rows[1],))
        self.assertEqual(self.errors,[])

    def test_sources_statuses_and_neutral_tables_use_their_own_signals(self):
        t=self.table
        self.mode.set("代理来源")
        self.assertIn("usage-web",{t.item(i,"tags")[0] for i in t.get_children()})
        self.mode.set("轮次明细")
        for i,state,tag in (("00","已完成","done"),("01","失败","failed"),("02","已中断","interrupted")):
            self.assertEqual(t.set("turn_fixture-"+i,"usage_status"),state)
            self.assertEqual(t.item("turn_fixture-"+i,"tags"),("usage-"+tag,))
        self.mode.set("会话汇总")
        self.assertEqual([t.item(i,"tags")[0] for i in t.get_children()[:2]],["usage-plain","usage-stripe"])
        self.mode.set("续作结果")
        self.assertEqual(t.item("outcome_发送前阻断","tags"),("usage-failed",))
        self.assertEqual(t.set("outcome_发送前阻断","input"),"1")
        self.assertEqual(t.item("outcome_再次中断","tags"),("usage-interrupted",))
        self.assertEqual(t.item("outcome_轮次结束","tags"),("usage-active",))
        self.assertEqual(self.errors,[])
