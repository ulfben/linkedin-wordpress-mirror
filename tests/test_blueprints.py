import json
import unittest
from pathlib import Path

from make.build_blueprints import fetch_bridge, main_bridge, recovery_bridge


class BlueprintTests(unittest.TestCase):
    def test_generated_files_and_account_neutrality(self):
        directory = Path(__file__).resolve().parents[1] / "make"
        for name, blueprint in [
            ("acquisition", main_bridge()),
            ("recovery", recovery_bridge()),
            ("fetch", fetch_bridge()),
        ]:
            self.assertEqual(json.loads((directory / f"{name}.blueprint.json").read_text(encoding="utf-8")), blueprint)
            serialized = json.dumps(blueprint)
            self.assertNotIn("__IMTCONN__", serialized)
            self.assertNotIn("custom-js", serialized)
            self.assertNotIn("wordpress:", serialized)
            self.assertNotIn("apiKeyAccount", serialized)
            self.assertNotIn("Bearer", serialized)
        self.assertEqual(main_bridge()["flow"][0]["parameters"]["limit"], 20)

    def test_every_call_to_the_receiver_uses_the_current_http_module(self):
        for blueprint, calls in ((main_bridge(), 2), (recovery_bridge(), 2), (fetch_bridge(), 3)):
            modules = [module for module in blueprint["flow"] if module["module"].startswith("http:")]
            self.assertEqual(len(modules), calls)
            for module in modules:
                self.assertEqual((module["module"], module["version"]), ("http:MakeRequest", 4))
                self.assertEqual(module["parameters"]["authenticationType"], "apiKeyConnection")
                self.assertNotIn("headers", module["mapper"])
                self.assertIs(module["mapper"]["parseResponse"], True)
                self.assertIs(module["mapper"]["stopOnHttpError"], True)
                self.assertIs(module["mapper"]["allowRedirects"], False)

    def test_fetch_blueprint_asks_for_requests_then_supplies_images(self):
        flow = fetch_bridge()["flow"]
        self.assertEqual(flow[0]["mapper"]["url"], "https://example.invalid/linkedin-mirror/prepare")
        self.assertEqual(flow[0]["mapper"]["jsonStringBodyContent"], '{"results":{}}')
        self.assertEqual(flow[1]["module"], "builtin:BasicFeeder")
        self.assertEqual(flow[1]["mapper"]["array"], "{{1.data.post_batches}}")
        self.assertEqual(flow[2]["module"], "linkedin:MakeAPICall")
        self.assertEqual(flow[2]["mapper"]["url"], "/rest/posts")
        self.assertEqual(flow[2]["mapper"]["qs"], [{"key": "ids", "value": "{{2.ids_query}}"}])
        self.assertEqual(flow[3]["module"], "json:TransformToJSON")
        self.assertEqual(flow[4]["mapper"]["object"], "{{2.ids}}")
        body = flow[5]["mapper"]["jsonStringBodyContent"]
        self.assertEqual(body, '{"requested_ids":{{5.json}},"response":{{4.json}}}')
        self.assertEqual(flow[6]["mapper"]["array"], "{{6.data.image_batches}}")
        self.assertEqual(flow[7]["mapper"]["qs"], [{"key": "ids", "value": "{{7.ids_query}}"}])
