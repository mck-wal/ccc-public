import unittest
from unittest.mock import MagicMock

from ccc.shell import Icon, Tray


class TrayStatusTests(unittest.TestCase):
    def make_tray(self):
        root = MagicMock()
        tray = Tray(root, MagicMock(), MagicMock())
        tray.hwnd = 45
        tray.info = Icon()
        tray.notify = MagicMock(return_value=True)
        return root, tray

    def test_set_tip_notifies_once_for_repeated_value(self):
        _, tray = self.make_tray()

        tray.set_tip("消息")
        tray.set_tip("消息")

        tray.notify.assert_called_once()
        self.assertEqual(tray.info.szTip, "消息")

    def test_set_tip_retries_when_notify_fails(self):
        _, tray = self.make_tray()
        tray.notify = MagicMock(side_effect=[False, True])

        tray.set_tip("消息")
        tray.set_tip("消息")

        self.assertEqual(tray.notify.call_count, 2)

    def test_set_tip_does_not_notify_without_window_handle(self):
        _, tray = self.make_tray()
        tray.hwnd = None

        tray.set_tip("消息")

        tray.notify.assert_not_called()

    def test_menu_schedules_quick_action_after_destroying_menu(self):
        root, tray = self.make_tray()
        action = MagicMock()
        events = []
        tray.quick_menu = lambda: [("刷新额度", action)]
        tray.create = MagicMock()
        tray.append = MagicMock()
        tray.track = MagicMock(return_value=10)
        tray.coords = MagicMock(return_value=(1, 2))
        tray.focus = MagicMock()
        tray.destroy = MagicMock(side_effect=lambda *args, **kwargs: events.append("destroy"))
        root.after_idle.side_effect = lambda callback: events.append("after_idle")

        tray.menu()

        self.assertEqual(events, ["destroy", "after_idle"])
        root.after_idle.assert_called_once_with(action)
        action.assert_not_called()


if __name__ == "__main__":
    unittest.main()
