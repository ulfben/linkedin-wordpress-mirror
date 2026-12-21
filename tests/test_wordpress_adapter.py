import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("php"), "PHP CLI is required to test the WordPress adapter")
class WordPressAdapterTests(unittest.TestCase):
    def run_adapter(self, scenario, **fields):
        tests = Path(__file__).resolve().parent
        adapter = tests.parent / "linkedin_mirror" / "wordpress.php"
        return subprocess.run(
            ["php", "-d", f"auto_prepend_file={tests / 'wordpress_adapter_stubs.php'}", str(adapter)],
            input=json.dumps(
                {"urn": "urn:li:share:1000000000000000000", "slug": "linkedin-share-1000000000000000000", **fields}
            ),
            text=True,
            capture_output=True,
            check=False,
            env={**os.environ, "LM_TEST_CASE": scenario},
        )

    def call(self, scenario, **fields):
        result = self.run_adapter(scenario, **fields)
        result.check_returncode()
        return json.loads(result.stdout)

    def test_create_draft_leaves_slug_for_wordpress(self):
        for scenario in ("new", "legacy"):
            with self.subTest(scenario=scenario):
                result = self.call(
                    scenario,
                    action="create_draft",
                    title="A readable title",
                    content="Example",
                    date_gmt="2023-08-03 12:30:00",
                    author=1,
                    category=0,
                    tag=0,
                    featured_id=None,
                )
                self.assertEqual(result, {"id": 42})

    def test_find_post_after_slug_changed(self):
        self.assertEqual(self.call("existing", action="find_post"), {"id": 42, "complete": True})

    def test_find_image_missing(self):
        result = self.call(
            "new",
            action="find_image",
            post_urn="urn:li:share:1000000000000000000",
            image_urn="urn:li:image:ExampleA",
            position=1,
        )
        self.assertEqual(result, {"id": None})

    def test_find_image_existing(self):
        result = self.call(
            "find_image",
            action="find_image",
            post_urn="urn:li:share:1000000000000000000",
            image_urn="urn:li:image:ExampleA",
            position=1,
        )
        self.assertEqual(result, {"id": 77, "url": "https://example.test/image.jpg"})

    def test_import_image_reuses_an_existing_attachment(self):
        result = self.call(
            "import_reuse",
            action="import_image",
            post_urn="urn:li:share:1000000000000000000",
            image_urn="urn:li:image:ExampleA",
            position=1,
        )
        self.assertEqual(result, {"id": 77, "url": "https://example.test/image.jpg"})

    def test_find_post_refuses_duplicates(self):
        result = self.run_adapter("duplicate", action="find_post")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Multiple WordPress posts match this LinkedIn source", result.stderr)
