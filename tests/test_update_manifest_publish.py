import json
from pathlib import Path
from runpy import run_path
import unittest

M = run_path(str(Path(__file__).resolve().parents[1] / "packaging" / "update_manifest.py"))
TAG = "v0.52.26"
NAME = "CCC-0.52.26-Windows-x64.zip"
HASH = "a" * 64
ROOT = M["ROOT"]


def release(**override):
    data = {"tag_name": TAG, "html_url": ROOT + "/tag/" + TAG, "draft": False,
            "prerelease": False, "assets": [{"name": NAME, "state": "uploaded", "size": 99,
                "digest": "sha256:" + HASH, "browser_download_url": ROOT + "/download/" + TAG + "/" + NAME}]}
    return dict(data, **override)


class TestStablePointerPublishing(unittest.TestCase):
    def test_pointer_metadata_from_confirmed_asset(self):
        raw = M["build_pointer"](release(), TAG, 99, HASH, " Change ")
        self.assertEqual(json.loads(raw), dict(schema=1, channel="stable", platform="windows-x64",
            tag=TAG, asset_name=NAME, asset_size=99, sha256=HASH, notes="Change"))

    def test_unpublished_or_wrong_asset_never_announced(self):
        for record in (release(draft=True), release(prerelease=True), release(assets=[]),
                       release(html_url="https://example.invalid/")):
            with self.assertRaises(ValueError):
                M["build_pointer"](record, TAG, 99, HASH, "")
        with self.assertRaises(ValueError):
            M["build_pointer"](release(), TAG, 99, "b"*64, "")
