"""Desktop absence is an observation, not a scheduler-wide pause or a server error."""
import unittest
from unittest.mock import patch
from ccc import quota
from ccc.desktop_presence import classify, manifest_main
from ccc.status_report import render
from tests import test_engine as base


class PresenceEvidence(unittest.TestCase):
    def test_official_desktop_distinguished_from_app_server_and_other_processes(self):
        base=r"C:\Program Files\WindowsApps\OpenAI.Codex_99.9_x64__publisher\app"
        installed=[(base+r"\Codex.exe","open")]
        self.assertEqual(classify([base+r"\Codex.exe",None],True,installed),"open")
        self.assertEqual(classify([base+r"\resources\codex.exe"],True,installed),"closed")
        self.assertEqual(classify([],True,installed),"closed")
        self.assertEqual(classify([],False,installed),"unknown")
        self.assertEqual(classify([None],True,installed),"unknown")
        self.assertEqual(classify([r"C:\Dev\Codex.exe"],True,installed),"closed")
        self.assertEqual(classify([],True,[]),"unknown")

    def test_current_shared_package_is_not_an_individual_codex_window(self):
        root=r"C:\WindowsApps\OpenAI.Codex_26.1215_abc"
        def main(exe):
            return manifest_main(root,'<Package><Applications><Application Id="App" Executable="'+exe+'"/></Applications></Package>')
        shared=main('app/ChatGPT.exe')
        self.assertEqual(classify([str(shared[0])],True,[shared]),"host")
        self.assertEqual(classify([],True,[shared]),"closed")
        self.assertIsNone(main('future/unsupported.exe'))



class EnginePresence(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_closed_desktop_does_not_prevent_background_dispatch(self):
        self.e._presence_reader=lambda:'closed'
        self.add("original")
        self.e.step()
        self.assertEqual(self.r.sent,[('original',base.DEFAULT)])
        self.assertEqual(self.db.diagnostics['codex_desktop'],'closed')
        self.assertFalse(self.db.diagnostics['quota_unavailable'])

    def test_closed_provider_failure_one_notice_then_reopen_recovers(self):
        now=self.clock
        state=['closed']
        self.e._presence_reader=lambda:state[0]
        original=self.r.read
        calls=[]
        def fails(_rpc,pool):
            calls.append(self.clock)
            from ccc.engine import InterruptedRead
            raise InterruptedRead("额度读取失败")
        self.r.read=fails
        trace=[]
        def wake(delay):
            trace.append((self.clock-now,delay,state[0]))
            self.clock+=delay
            if self.clock>=now+100:
                if state[0]=='open':
                    if self.e.snap.get('state')=='active':
                        self.e.stop.set()
                else:
                    state[0]='open'
                    self.r.read=original
            self.assertLess(len(trace),40)
        with patch.object(self.e.woken,'wait',side_effect=wake):
            self.e.run()
        texts=[r[1] for r in self.db.events()]
        self.assertEqual(sum('Codex 已关闭' in r for r in texts),1)
        self.assertEqual(sum('Codex 已打开' in r for r in texts),1)
        self.assertFalse(any('自动重试' in r for r in texts))
        self.assertGreater(len(calls),1)
        self.assertLess(len(calls),len(trace)) # desktop checks do not reissue a quota query
        self.assertFalse(self.db.diagnostics['quota_unavailable'])
        self.assertEqual(self.e.snap['state'],'active')
        self.assertEqual(self.db.diagnostics['codex_desktop'],'open')

    def test_unknown_presence_does_not_label_backend_errors_as_closed(self):
        self.e._presence_reader=lambda:'unknown'
        self.e.limits=quota
        def fail(method,*args):
            if method=='account/read': return {'account':{'email':'test@example.invalid'}}
            raise OSError('backend')
        self.r.call=fail
        delay=[]
        def wake(d):
            delay.append(d)
            self.clock+=d
            if len(delay)>=8:self.e.stop.set()
        with patch.object(self.e.woken,'wait',side_effect=wake): self.e.run()
        text=repr(self.db.events())
        self.assertEqual(text.count('额度读取失败'),1)
        self.assertNotIn('Codex 已关闭',text)
        self.assertTrue(self.db.diagnostics['quota_unavailable'])

    def test_closed_desktop_does_not_hide_account_mismatch(self):
        self.e._presence_reader=lambda:'closed'
        self.r.acct='different'
        with patch.object(self.e.woken,'wait',side_effect=lambda d:self.e.stop.set()): self.e.run()
        self.assertIn('账户或权限不匹配',repr(self.db.events()))
        self.assertFalse(self.r.sent)

    def test_closed_does_not_hide_application_rpc_or_configuration_failure(self):
        from ccc.rpc import RpcError
        self.e._presence_reader=lambda:'closed'
        self.e.limits=quota
        def fail(method,*args):
            if method=='account/read':return {'account':{'email':'test@example.invalid'}}
            raise RpcError('application rejected request; details must stay private')
        self.r.call=fail
        with patch.object(self.e.woken,'wait',side_effect=lambda d:self.e.stop.set()):self.e.run()
        logs=repr(self.db.events())
        self.assertIn('额度读取失败',logs)
        self.assertNotIn('private',logs)

    def test_shared_reopen_forces_read_without_claiming_a_codex_tab(self):
        state=['closed']
        self.e._presence_reader=lambda:state[0]
        self.e._check_desktop(self.clock)
        self.e.next_read=self.clock+500
        state[0]='host'
        self.e._check_desktop(self.clock+16)
        self.assertEqual(self.e.next_read,0)
        self.assertEqual(self.db.diagnostics['codex_desktop'],'unknown')
        self.assertTrue(self.db.diagnostics['codex_shared_host'])

    def test_short_read_flaps_do_not_repeat_same_transient_notice(self):
        from ccc.engine import InterruptedRead
        exc=InterruptedRead("额度读取失败")
        def notices():
            return sum("额度读取失败" in row[1] for row in self.db.events())
        self.e._probe_notice(exc)
        self.e.probe(self.r)
        self.clock+=60
        self.e._probe_notice(exc)
        self.assertEqual(notices(),1)
        self.e.probe(self.r)
        self.clock+=901
        self.e._probe_notice(exc)
        self.assertEqual(notices(),2)

    def test_report_closed_and_unavailable_are_distinct(self):
        self.db.report_status(codex_desktop='closed',probe_errors=7,quota_unavailable=True)
        text=render(self.db,now=self.clock)
        self.assertIn('Codex 已关闭',text)
        self.assertIn('后台暂未读到额度',text)
        self.assertNotIn('连续 7 次',text)
        self.db.report_status(codex_desktop='open')
        self.assertIn('连续 7 次',render(self.db,now=self.clock))
