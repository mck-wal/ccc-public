"""Read-only contract tests for the official, runtime-driven model picker."""
import unittest

from ccc import catalog


def row(model, efforts, *, default=None, display=None, **extras):
    return {"model": model, "displayName": display or model, "hidden": False,
            "supportedReasoningEfforts": [{"reasoningEffort": e} for e in efforts],
            "defaultReasoningEffort": default or efforts[0]} | extras


class FakeRPC:
    def __init__(self, *results):
        self.calls = []
        self.results = iter(results)

    def call(self, method, params):
        self.calls.append((method, params))
        return next(self.results)


class CatalogTests(unittest.TestCase):
    def test_server_names_and_future_efforts_not_hardcoded_and_web_separate(self):
        web = "chatgpt-web/future-instant"
        rpc = FakeRPC({"data": [row("next-family-1", ["light", "deep3", "light"], default="deep3",
                                    display="Next Family", isDefault=True),
                                row(web, ["light"], display="Future Instant (Web)")],
                       "nextCursor": "more"},
                      {"data": [row("invisible", ["low"], hidden=True),
                                row("thirdparty/model", ["low"]),
                                row("native-from-another-provider", ["low"], modelProvider="other"),
                                row("next-family-2", ["new-effort"])]})
        got = catalog.fetch(rpc)
        self.assertEqual(got, {"next-family-1": ["deep3", "light"],
                               "next-family-2": ["new-effort"]})
        self.assertEqual(got.web, {web: ["light"]})
        self.assertEqual(got.labels[web], "Future Instant (Web)")
        self.assertEqual(got.labels["next-family-1"], "Next Family")
        self.assertEqual(got.default, "next-family-1")
        self.assertTrue(all(m == "model/list" and p["modelProvider"] == "openai"
                            and p["includeHidden"] is False for m, p in rpc.calls))
        self.assertEqual(rpc.calls[-1][1]["cursor"], "more")

    def test_does_not_fold_web_or_unknown_namespace_to_native(self):
        for value, expected in [
            ("gpt-6-luna", "native"), ("codex-mini", "native"),
            ("chatgpt-web/new", "web"), ("chatgpt-web/a/b", None),
            ("ghost-provider/gpt-6-luna", None), ("gpt-6-luna\\n", None),
            ("", None), (None, None)
        ]:
            with self.subTest(value=value):
                self.assertEqual(catalog.model_route(value), expected)

    def test_workspace_default_can_be_web_but_cannot_be_misclassified(self):
        models = catalog.Catalog()
        models.default = "next-native"
        rpc = FakeRPC({"config":{"model":"chatgpt-web/explicit", "model_provider":"openai"}},
                      {"config": {"model":None,"model_provider":None}},
                      {"config":{"model":"next-native","model_provider":"third-party"}})
        self.assertEqual(catalog.configured_appointment_model(rpc,"workspace",models),
                         "chatgpt-web/explicit")
        self.assertEqual(catalog.configured_appointment_model(rpc,"workspace",models),
                         "next-native")
        with self.assertRaises(ValueError):
            catalog.configured_appointment_model(rpc,"workspace",models)
        self.assertTrue(all(m == "config/read" and p == {"cwd":"workspace","includeLayers":False}
                            for m,p in rpc.calls))
