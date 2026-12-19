import unittest

from ccc.conflict import same_dir
from ccc.paths import same_path


class PathEquivalenceTests(unittest.TestCase):
    def test_extended_length_path_matches_normal_path(self):
        normal = r"C:\Work\中文 项目"
        extended = r"\\?\C:\Work\中文 项目"
        self.assertTrue(same_path(normal, extended))
        self.assertTrue(same_path("c:\\work\\中文 项目\\", extended))

    def test_different_drive_and_subdirectory_do_not_match(self):
        normal = r"C:\Work\中文 项目"
        self.assertFalse(same_path(normal, r"D:\Work\中文 项目"))
        self.assertFalse(same_path(normal, normal + r"\child"))

    def test_device_namespace_does_not_match_normal_path(self):
        self.assertFalse(same_path(
            r"C:\Work\中文 项目", r"\\.\C:\Work\中文 项目"))

    def test_extended_paths_with_dot_segments_or_trailing_dot_stay_distinct(self):
        self.assertFalse(same_path(
            r"C:\Secret", r"\\?\C:\Work\..\Secret"))
        self.assertFalse(same_path(
            r"C:\Work\x", r"\\?\C:\Work.\x"))

    def test_drive_root_is_not_a_directory_conflict(self):
        self.assertFalse(same_dir("C:\\", "C:\\"))


if __name__ == "__main__":
    unittest.main()
