import unittest
from tests import test_engine as base
from ccc import shell
from unittest.mock import Mock

class Tasks(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_priority(self):
        self.add('original')
        b=self.add()
        self.db.edit(b,priority=0,group='队列')
        self.assertEqual(self.db.jobs()[0]['folder'],'队列')
        self.e.step()
        self.assertEqual([tid for tid,_ in self.r.sent],['new','original'])

    def test_schedule(self):
        b=self.add()
        self.db.edit(b,due=self.clock+8)
        self.assertLessEqual(self.e.step(),8)
        self.assertFalse(self.r.sent)
        self.clock+=8
        self.e.step()
        self.assertEqual(self.r.sent,[('new','do')])

    def test_notification(self):
        self.assertFalse(self.db.get("notifications"))
        self.db.set(notifications=True)
        b=self.add()
        self.db.change(b,'wait',state='check',note='请核对')
        tray=shell.Tray(Mock(),Mock(),Mock())
        tray.hwnd=45
        tray.notify=Mock(return_value=True)
        self.assertTrue(tray.alert(self.db.alerts.popleft()))
        self.assertEqual(tray.notify.call_args.args[0],1)
        self.db.set(notifications=False)
        self.db.change(b,'check',state='done')
        self.assertFalse(self.db.alerts)

    def test_usage(self):
        self.add('original')
        row=self.db.jobs()[0]
        data=dict(input_tokens=100,output_tokens=10,cached_input_tokens=80,reasoning_output_tokens=7,total_tokens=110)
        for _ in range(2):
            self.db.record_usage(row,data)
        self.assertEqual([r['total'] for r in self.db.usage_rows()],[110])
