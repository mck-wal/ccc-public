import unittest
from unittest.mock import patch, MagicMock
from ccc import shell

class WindowsTests(unittest.TestCase):
    def test_value_quotes(self):
        with patch.object(shell.sys,'executable',r'C:\Program Files\Python\python.exe'),patch.object(shell.Path,'is_file',return_value=True):
            self.assertTrue(shell.command().startswith('"C:\\Program Files\\Python\\pythonw.exe" -B '))
            self.assertTrue(shell.command().endswith(' --tray'))
    def test_conflict(self):
        with patch.object(shell,'startup_value',return_value="other"),patch.object(shell.winreg,"CreateKeyEx") as create:
            with self.assertRaises(RuntimeError):
                shell.set_startup(False)
            create.assert_not_called()
    def test_register(self):
        for enabled in (True,False):
            with patch.object(shell,'startup_value',side_effect=[None,shell.command()] if enabled else [shell.command(),None]), \
                    patch.object(shell.winreg,"CreateKeyEx"),patch.object(shell.winreg,"SetValueEx") as put,patch.object(shell.winreg,"DeleteValue") as delete:
                shell.set_startup(enabled)
                self.assertEqual(put.called,enabled)
                self.assertEqual(delete.called,not enabled)
    def test_tray(self):
        root=MagicMock()
        root.winfo_id.return_value=45
        root.after.side_effect=["poll-1","poll-2"]
        tray=shell.Tray(root,MagicMock(),MagicMock())
        tray.install=tray.remove=tray.notify=MagicMock(return_value=True)
        tray.register=MagicMock(side_effect=[15,16])
        tray.icon=MagicMock(return_value=1)
        tray.load_image=MagicMock(return_value=123)
        tray.destroy_icon=MagicMock(return_value=True)
        tray.menu=MagicMock()
        self.assertTrue(tray.start())
        tray.load_image.assert_called_once_with(None,str(tray.icon_path),1,0,0,0x10)
        self.assertEqual(tray.info.hIcon,123)
        tray.handler(45,15,1,0x202,1,0)
        tray.handler(45,15,1,0x205,1,0)
        root.after_idle.assert_not_called()
        tray.menu.assert_not_called()
        self.assertEqual(root.after.call_count,1)
        self.assertEqual(tray.actions.qsize(),2)
        tray._drain_actions()
        tray.show.assert_called_once_with()
        tray.menu.assert_called_once_with()
        self.assertEqual(root.after.call_args_list[-1].args,(100,tray._drain_actions))
        tray.stop()
        root.after_cancel.assert_called_once_with("poll-2")
        self.assertIsNone(tray.hwnd)
        tray.destroy_icon.assert_called_once_with(123)
