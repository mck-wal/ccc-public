import json
import os
import tkinter as tk
import unittest
from unittest.mock import Mock

from ccc.store import Store
from ccc.workspace_strip import OtherWorkspaces,describe
from ccc.workspaces import account_key

NOW=1800000000
ACTIVE=account_key("personal")
A="5df098a6cd00f123"
B="5df098a6cd01f123"


def saved(key=A,used=39,reset=NOW+1800,state="active",at=NOW):
    return key,"Business · #"+key[-5:],at,state,used,reset


class Readings(unittest.TestCase):
    def setUp(self):
        self.s=Store(":memory:")
        self.addCleanup(self.s.close)
        self.s.set(account=ACTIVE,profile_user="verified",pool="codex",quota={"account":ACTIVE,"pool":"codex"})

    def put(self,key,*,pool="codex",at=NOW,raw=None):
        q=dict(account=key,pool=pool,five_used=5,five_reset=NOW+1200,state="active")
        with self.s.db:
            self.s.db.execute("""insert into workspaces(account,pool,plan,observed,quota)
                values(?,?,?,?,?)""",(key,pool,"Business",at,json.dumps(q) if raw is None else raw))

    def test_excludes_other_pools_active_and_unverified_and_disambiguates_same_plan(self):
        self.put(A);self.put(B,at=NOW-10);self.put(A,pool="other")
        self.put(ACTIVE);self.put("private-email@example.invalid");self.put(account_key("unknown"),at=0)
        self.put(account_key("broken"),raw="{")
        self.put(account_key("wrong"),raw=json.dumps(dict(account=A,pool="codex",state="active")))
        before=self.s.db.total_changes
        entries=self.s.other_workspace_readings()
        self.assertEqual([r[0] for r in entries],[A,B])
        self.assertEqual(len({r[1] for r in entries}),2)
        self.assertTrue(all(key not in title and "Business" in title for key,title,*rest in entries))
        self.assertEqual(before,self.s.db.total_changes)
        self.s.report_status(workspace_error="unverified")
        self.assertFalse(self.s.other_workspace_readings())
        self.s.report_status(workspace_error="")
        self.s.set(quota={})
        self.assertFalse(self.s.other_workspace_readings())
        self.s.set(quota={"account":ACTIVE,"pool":"codex"},profile_user="")
        self.assertFalse(self.s.other_workspace_readings())

    def test_clock_only_expires_estimate_never_manufactures_refill(self):
        r=saved(used=100)
        a,until,stamp,attention,deadline=describe(r,NOW)
        self.assertEqual(a,"五小时上次剩余 0%")
        self.assertIn("预计重置",until)
        self.assertRegex(stamp,"上午|下午")
        self.assertEqual(deadline,NOW+1800)
        for t in (deadline,deadline+3600*24*365):
            a,until,_,attention,deadline2=describe(r,t)
            self.assertIn("待刷新",until)
            self.assertEqual(a,"五小时上次剩余 0%")
            self.assertTrue(attention)
            self.assertIsNone(deadline2)

    def test_idle_unknown_invalid_and_missing_are_not_predictions(self):
        for row in (saved(used=0,state="idle"),saved(used=0,state="blocked"),
                    saved(reset=None),saved(reset=1e18),saved(at=NOW+4000)):
            self.assertNotIn("预计重置",describe(row,NOW)[1])
        self.assertNotIn("%",describe(saved(used=True),NOW)[0])
        self.assertNotIn("%",describe(saved(used=float("nan")),NOW)[0])


@unittest.skipUnless(os.environ.get("CCC_ISOLATED_UI")=="1","mapped private desktop only")
class StripUI(unittest.TestCase):
    def test_switch_is_local_and_deadline_changes_without_reads(self):
        root=tk.Tk(); self.addCleanup(root.destroy)
        root.geometry("800x300+20+20")
        source=Mock(spec=["other_workspace_readings"])
        source.other_workspace_readings.return_value=(saved(),saved(B,used=82,reset=NOW+2))
        strip=OtherWorkspaces(root,source)
        strip.update(1,NOW);root.update()
        self.assertTrue(strip.panel.winfo_viewable())
        titles=[strip.menu.entrycget(i,"label") for i in range(2)]
        self.assertIn("上次剩余 61%",titles[0])
        self.assertIn("上次剩余 18%",titles[1])
        strip.menu.invoke(1);root.update()
        self.assertEqual(strip.amount["text"],"五小时上次剩余 18%")
        strip.update(1,NOW+2);root.update()
        self.assertIn("待刷新",strip.when["text"])
        self.assertIn("18%",strip.amount["text"])
        source.other_workspace_readings.assert_called_once_with()
        source.other_workspace_readings.return_value=()
        strip.update(2,NOW+2);root.update()
        self.assertFalse(strip.panel.winfo_ismapped())
        self.assertFalse(strip.host.winfo_manager())
        self.assertEqual(strip.menu.index("end"),None)

    def test_geometry_keeps_all_details_visible_narrow_to_wide(self):
        for scale in (1,1.5,2):
            root=tk.Tk()
            try:
                root.tk.call("tk","scaling",scale)
                root.geometry("750x320+20+20")
                source=Mock(spec=["other_workspace_readings"])
                source.other_workspace_readings.return_value=(saved(reset=NOW-10),saved(B))
                strip=OtherWorkspaces(root,source)
                strip.update(0,NOW);root.update()
                for width in (360,525,900):
                    root.geometry(f"{width}x360+20+20");root.update()
                    left=strip.panel.winfo_rootx()
                    right=left+strip.panel.winfo_width()
                    for w in (strip.caption,strip.pick,strip.observed,strip.when,strip.amount):
                        self.assertTrue(w.winfo_viewable())
                        self.assertGreaterEqual(w.winfo_rootx(),left)
                        self.assertLessEqual(w.winfo_rootx()+w.winfo_width(),right,(scale,width,w))
                        self.assertGreaterEqual(w.winfo_height(),w.winfo_reqheight())
                        self.assertGreaterEqual(w.winfo_width(),w.winfo_reqwidth())
                root.withdraw()
            finally:
                root.destroy()
