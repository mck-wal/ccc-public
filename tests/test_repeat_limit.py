import unittest
from tests import test_periodic_queue as base

class RepeatLimit(unittest.TestCase):
    setUp = base.Periodic.setUp
    tearDown = base.Periodic.tearDown

    def test_default_is_unlimited(self):
        self.assertEqual(self.db.jobs()[0]['remaining'], 0)

    def test_completion_limit(self):
        self.db.edit(self.j, remaining=2)
        self.db.change(self.j, 'wait', state='running')
        self.db.change(self.j, 'running', state='done')
        jobs = self.db.jobs()
        self.assertEqual((len(jobs), jobs[1]['remaining']), (2, 1))
        next_id = jobs[1]['id']
        self.db.change(next_id, 'wait', state='running')
        self.db.change(next_id, 'running', state='done')
        self.assertEqual(len(self.db.jobs()), 2)

    def test_failed_stale_done_does_not_consume(self):
        self.db.edit(self.j, remaining=2)
        self.db.change(self.j, 'wait', state='running')
        self.db.change(self.j, 'running', state='check',note='需核对异常轮次')
        self.assertFalse(self.db.change(self.j, 'running', state='done'))
        self.assertEqual(self.db.jobs()[0]['remaining'], 2)
        self.assertEqual(len(self.db.jobs()), 1)

    def test_wait_resume_does_not_consume(self):
        self.db.edit(self.j, remaining=2)
        self.db.change(self.j, 'wait', state='running')
        self.db.change(self.j, 'running', state='wait', kind='resume', prompt='continue')
        self.assertEqual(self.db.jobs()[0]['remaining'], 2)
        self.db.change(self.j, 'wait', state='running')
        self.db.change(self.j, 'running', state='done')
        self.assertEqual(self.db.jobs()[1]['remaining'], 1)

    def test_remaining_one_survives_restart(self):
        self.db.edit(self.j, remaining=1)
        self.db.close()
        self.db = base.Store(self.file)
        self.assertEqual(self.db.jobs()[0]['remaining'], 1)
        self.db.change(self.j, 'wait', state='running')
        self.db.change(self.j, 'running', state='done')
        self.assertEqual(len(self.db.jobs()), 1)

    def test_invalid_remaining(self):
        for value in (-1, True, 10000):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.db.edit(self.j, remaining=value)
