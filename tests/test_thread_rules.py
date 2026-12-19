import unittest

from ccc.store import Store


class ThreadRulesTests(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:")
        self.addCleanup(self.s.close)

    def configure(self, **overrides):
        settings = {
            "only_listed": True,
            "allow_threads": ["t"],
            "skip_threads": [],
            "skip_models": [],
        }
        settings.update(overrides)
        self.s.set(**settings)

    def test_listed_resume_is_allowed(self):
        self.configure()
        self.assertFalse(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))

    def test_unlisted_resume_is_excluded(self):
        self.configure()
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="other", model="m")))

    def test_thread_exclusion_overrides_allowlist(self):
        self.configure(skip_threads=["t"])
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))

    def test_model_exclusion_overrides_allowlist(self):
        self.configure(skip_models=["m"])
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))

    def test_empty_allowlist_excludes_all_resumes(self):
        self.configure(allow_threads=[])
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))

    def test_new_thread_is_unaffected(self):
        self.configure(allow_threads=[])
        self.assertFalse(self.s.excluded(dict(kind="new", thread_id="other", model="m")))

    def test_disabled_allowlist_preserves_existing_exclusions(self):
        self.configure(only_listed=False)
        self.assertFalse(self.s.excluded(dict(kind="resume", thread_id="other", model="m")))
        self.configure(only_listed=False, skip_threads=["t"])
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))
        self.configure(only_listed=False, skip_models=["m"])
        self.assertTrue(self.s.excluded(dict(kind="resume", thread_id="t", model="m")))


if __name__ == "__main__":
    unittest.main()
