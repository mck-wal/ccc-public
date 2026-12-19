import unittest
from ccc.thread_ids import parse
from tests import test_engine as base

TID="01a265aa-56bb-7878-baab-123412341234"


class Input(unittest.TestCase):
    def test_multi_source(self):
        uri="codex://threads/"+TID
        self.assertEqual(parse(f" \n{TID.upper()}\n{uri}\n[标题]({uri})\n"),[TID])
        self.assertEqual(parse(""),[])

    def test_inexact_or_untrusted_input(self):
        for val in (TID[:-1],"*","broken",TID+" "+TID,"https://example.org/"+TID,"codex://threads/"+TID+"?x=1"):
            with self.assertRaises(ValueError):
                parse(val)

    def test_large_paste(self):
        with self.assertRaises(ValueError):
            parse("\n".join(TID[:-4]+f"{i:04d}" for i in range(501)))


class CheckBeforeSend(unittest.TestCase):
    setUp=base.Tests.setUp
    tearDown=base.Tests.tearDown
    add=base.Tests.add

    def test_rule_changed_after_queueing(self):
        self.add(TID)
        self.db.set(only_listed=True,allow_threads=[])
        self.e.step()
        self.assertEqual(self.r.sent,[])
        self.assertEqual(self.db.jobs()[0]["state"],"wait")
        self.db.set(allow_threads=[TID])
        self.e.step()
        self.assertEqual(len(self.r.sent),1)
