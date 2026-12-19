import json
import unittest
from unittest.mock import patch
from tests import test_follow as base
from ccc.follow import collect

class MetricModels(unittest.TestCase):
    setUp=base.Follow.setUp

    def test_model_belongs_to_its_own_turn(self):
        items=self.file.read_text().splitlines()
        items.insert(1,json.dumps(dict(type="turn_context",payload=dict(turn_id="one",model="gpt-original"))))
        self.file.write_text("\n".join(items))
        collect(self.s,self.watch,"owner",base.WHEN)
        self.assertEqual(self.s.usage_rows()[0]["model"],"gpt-original")
        with patch("ccc.follow.completed") as scan:
            collect(self.s,self.watch,"owner",base.WHEN+30)
            scan.assert_not_called()

    def test_write_failure_leaves_cache_open_for_retry(self):
        with patch.object(self.s,"record_batch",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                collect(self.s,self.watch,"owner",base.WHEN)
        self.assertNotIn(base.TID,self.watch.follow_cache)
        collect(self.s,self.watch,"owner",base.WHEN+30)
        self.assertEqual(len(self.s.usage_rows()),1)
