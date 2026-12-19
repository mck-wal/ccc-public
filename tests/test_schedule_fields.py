import unittest
from datetime import datetime

from ccc.schedule_fields import PRESETS, _ceil_minute, _reset_snapshot, resolve_due
from ccc.deadline_ui import parse, PRESETS as DEADLINE_PRESETS


class StoreStub:
    def __init__(self, values):
        self.values = values

    def get(self, key):
        return self.values.get(key)


class ScheduleFieldsTests(unittest.TestCase):
    def snapshot(self, **overrides):
        values = {
            "quota": {"account": "acct-1", "pool": "codex", "state": "active",
                      "five_reset": 2000, "week_reset": 3000},
            "account": "acct-1", "pool": "codex", "last_probe": 950,
        }
        values.update(overrides)
        return StoreStub(values)

    def test_only_fresh_current_account_snapshot_enables_reset(self):
        self.assertEqual(_reset_snapshot(self.snapshot(), "five_reset", 1000), 2000)
        self.assertIsNone(_reset_snapshot(self.snapshot(last_probe=700), "five_reset", 1000))
        self.assertIsNone(_reset_snapshot(self.snapshot(account="other"), "five_reset", 1000))
        self.assertIsNone(_reset_snapshot(self.snapshot(quota={"account": "old", "pool": "codex",
            "state": "active", "five_reset": 2000}), "five_reset", 1000))
        self.assertIsNone(_reset_snapshot(self.snapshot(), "five_reset", 2001))

    def test_due_presets_require_intent_and_future_values(self):
        self.assertEqual(resolve_due(PRESETS[0], "", {}, 1000), 0)
        self.assertEqual(resolve_due(PRESETS[1], "", {PRESETS[1]: 2000}, 1000), 2040)
        with self.assertRaisesRegex(ValueError, "稍后"):
            resolve_due(PRESETS[3], "", {}, 1000)
        unavailable = "下次五小时额度重置（不可用：当前账户重置快照缺失或过期）"
        with self.assertRaisesRegex(ValueError, "快照不可用"):
            resolve_due(unavailable, "", {}, 1000)
        with self.assertRaisesRegex(ValueError, "失效"):
            resolve_due(PRESETS[1], "", {PRESETS[1]: 999}, 1000)

    def test_quota_reset_due_rounds_up_to_displayable_minute(self):
        self.assertEqual(_ceil_minute(2041), 2100)
        self.assertEqual(_ceil_minute(2100), 2100)
        self.assertEqual(resolve_due(PRESETS[1], "", {PRESETS[1]: 2041}, 1000), 2100)

    def test_custom_due_and_deadline_parsing(self):
        stamp = int(datetime(2030, 1, 2, 3, 4).timestamp())
        self.assertEqual(resolve_due(PRESETS[4], "2030-01-02 03:04", {}, 1000), stamp)
        with self.assertRaisesRegex(ValueError, "未来时间"):
            resolve_due(PRESETS[4], "2020-01-01 00:01", {}, int(datetime(2021, 1, 1).timestamp()))
        self.assertEqual(parse("2030-01-02 03:04").minute, 4)
        self.assertEqual(DEADLINE_PRESETS[1:3], ("预约后 30 分钟", "预约后 1 小时"))


if __name__ == "__main__":
    unittest.main()

