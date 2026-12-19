import unittest

from ccc.dependency import reason


class DependencyIndexTests(unittest.TestCase):
    def test_list_and_id_index_match(self):
        cases = [
            (0, None, ''),
            (1, {'id': 1, 'state': 'done'}, ''),
            (1, None, '找不到前置任务 1'),
            (1, {'id': 1, 'state': 'wait'}, '前置任务 1 等待执行，尚未完成'),
            (1, {'id': 1, 'state': 'pause'}, '前置任务 1 已暂停，尚未完成'),
            (1, {'id': 1, 'state': 'running'}, '前置任务 1 正在运行，尚未完成'),
            (1, {'id': 1, 'state': 'check'}, '前置任务 1 需要核对，尚未完成'),
            (1, {'id': 1, 'state': 'cancel'}, '前置任务 1 已取消，尚未完成'),
            (None, None, ''),
        ]
        for parent_id, parent, expected in cases:
            with self.subTest(parent_id=parent_id, parent=parent):
                row = {'id': 9, 'parent_id': parent_id}
                rows = [] if parent is None else [parent]
                indexed = {} if parent is None else {parent_id: parent}
                self.assertEqual(reason(row, rows), expected)
                self.assertEqual(reason(row, indexed), expected)
