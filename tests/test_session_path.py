import os
import tempfile
import unittest
from pathlib import Path
from ccc.detect import Watch


class SessionPathTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.file=self.base/"sessions"/"rollout-abc.jsonl"
        self.file.parent.mkdir()
        self.file.touch()
        self.watch=Watch(self.base)

    @unittest.skipUnless(os.name=="nt","Windows drive prefix")
    def test_prefixed_file_and_home(self):
        prefixed="\\\\?\\"+str(self.file)
        self.assertEqual(self.watch.session_file(prefixed,"abc"),self.file)
        self.assertEqual(Watch("\\\\?\\"+str(self.base)).session_file(self.file,"abc"),self.file)
        self.assertIsNone(self.watch.session_file("\\\\?\\UNC\\host\\share\\rollout-abc.jsonl","abc"))

    def test_reject_outside_mismatch_and_missing(self):
        outside=self.base/"rollout-abc.jsonl"
        outside.touch()
        self.assertIsNone(self.watch.session_file(outside,"abc"))
        self.assertIsNone(self.watch.session_file(self.file.parent/".."/outside.name,"abc"))
        self.assertIsNone(self.watch.session_file(self.file,"mismatch"))
        self.assertIsNone(self.watch.session_file(self.file.parent/"abc.jsonl","abc"))
        self.assertEqual(self.watch.session_file(self.file,"abc"),self.file)
