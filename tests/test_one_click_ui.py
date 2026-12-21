import queue
import time
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from ccc import release_update, release_update_ui
from tests.test_appointment_ui import widget_with_text


class OneClickUiTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(self.root.destroy)
        self.addCleanup(self.cancel_timers)
        self.page = tk.Frame(self.root)
        self.page.pack(fill="both")
        self.release = release_update.Release("90.1.0", "newer", "新版本")
        self.checker = Mock(return_value=self.release)
        self.call = queue.Queue()
        self.updater = SimpleNamespace(eligible=lambda r: r is self.release,
                                      prepare=self.prepare, apply=self.apply)
        self.applied = []
        self.browser = Mock(return_value=True)

    def cancel_timers(self):
        for cb in self.root.tk.call("after", "info"):
            self.root.after_cancel(cb)

    def prepare(self, release, progress):
        self.call.put(release)
        progress(50, 100)
        return "validated-plan"

    def apply(self, plan, notify):
        self.applied.append(plan)
        notify("已验证，等待任务空闲", False)

    def wait(self, condition):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            self.root.update()
            if condition():
                return
            time.sleep(.01)
        self.fail("UI did not reach expected state")

    def test_check_never_downloads_and_only_explicit_click_transfers_plan(self):
        release_update_ui.build(self.page, checker=self.checker, updater=self.updater,
                                browser=self.browser)
        self.root.update()
        check = widget_with_text(self.page, "检查更新")
        update = widget_with_text(self.page, "下载并更新")
        self.assertFalse(update.winfo_ismapped())
        check.invoke()
        self.wait(update.winfo_ismapped)
        self.assertTrue(self.call.empty())
        self.assertFalse(self.applied)
        update.invoke()
        update.invoke()
        self.wait(lambda: bool(self.applied))
        self.assertIs(self.call.get_nowait(), self.release)
        self.assertTrue(self.call.empty())
        self.assertEqual(self.applied, ["validated-plan"])
        self.assertTrue(widget_with_text(self.page,"已验证，等待任务空闲").winfo_ismapped())
        self.browser.assert_not_called()

    def test_manual_fallback_has_no_install_button(self):
        self.updater.eligible = lambda r: False
        release_update_ui.build(self.page, checker=self.checker, updater=self.updater)
        check = widget_with_text(self.page, "检查更新")
        check.invoke()
        self.wait(lambda: not check.instate(["disabled"]))
        self.assertFalse(widget_with_text(self.page, "下载并更新").winfo_ismapped())
        self.assertTrue(self.call.empty())

    def test_failed_download_never_calls_install(self):
        self.updater.prepare = Mock(side_effect=release_update.UpdateUnavailable("发布签名无法验证"))
        release_update_ui.build(self.page, checker=self.checker, updater=self.updater)
        widget_with_text(self.page, "检查更新").invoke()
        install = widget_with_text(self.page, "下载并更新")
        self.wait(install.winfo_ismapped)
        install.invoke()
        self.wait(lambda: not install.instate(["disabled"]))
        self.assertFalse(self.applied)
        self.assertTrue(widget_with_text(self.page, "发布签名无法验证").winfo_ismapped())
