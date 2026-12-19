from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from ccc.reset_radar import ResetRadar

NOW=1797662400

def notice(**values):
    row=dict(id="example",kind="automatic",status="announced",official=True,
        title="Example",source_url="https://openai.com/example",published_at=NOW-100,
        starts_at=NOW+3600,ends_at=None,confirmed_at=None,scope="Plus",precision="instant")
    return dict(row,**values)

class TestRadar(unittest.TestCase):
    def setUp(self):
        d=TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)/"radar.json"
        self.sample=notice()
        self.radar=self.make()
    def make(self):
        return ResetRadar(self.path,now=lambda:NOW,source=lambda:([self.sample],{"fixture":"ok"}))
    def test_official_notice_once_and_after_reopen(self):
        self.radar._poll()
        self.assertIn("官方重置预告",self.radar.drain_alerts()[0])
        self.radar=self.make()
        self.radar._poll()
        self.assertEqual(self.radar.drain_alerts(),[])
    def test_unverified_and_card_do_not_notify(self):
        self.sample=notice(official=False)
        self.radar._poll()
        self.sample=notice(kind="banked",id="card")
        self.radar._poll()
        self.assertEqual(self.radar.drain_alerts(),[])
    def test_changed_and_cancelled(self):
        self.radar._poll()
        self.radar.drain_alerts()
        self.sample=notice(starts_at=NOW+7200)
        self.radar._poll()
        self.assertIn("时间更新",self.radar.drain_alerts()[0])
        self.sample=notice(status="cancelled",starts_at=NOW+7200)
        self.radar._poll()
        self.assertIn("官方取消重置",self.radar.drain_alerts()[0])
    def test_silence_and_insufficient(self):
        self.radar.set_notify(False)
        self.radar._poll()
        self.assertEqual(self.radar.drain_alerts(),[])
        self.assertIsNone(self.radar.view()["forecast"]["24h"]["probability"])
    def test_local_scopes_and_natural(self):
        q=dict(account="first",pool="codex",state="active",five_used=70,five_reset=NOW+100,
               week_used=30,week_reset=NOW+100000)
        self.radar.observe(q,NOW)
        fresh=dict(q,five_used=0,five_reset=NOW+18100)
        self.radar.observe(dict(fresh,account="other"),NOW+102)
        self.assertFalse(self.radar.view("other","codex")["local"])
        self.radar.observe(fresh,NOW+102)
        self.assertEqual(self.radar.view("first","codex")["local"][0]["kind"],"例行窗口刷新")
        self.assertFalse(self.radar.view("first","other")["local"])
        self.radar.observe(dict(fresh,week_used=0),NOW+180)
        self.assertEqual(self.radar.view("first","codex")["local"][1]["kind"],"额度提前回升")
        self.assertFalse(self.radar.drain_alerts())
