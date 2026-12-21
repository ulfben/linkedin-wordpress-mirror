import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("php"), "PHP CLI is required to test the WordPress adapter")
class WordPressAdapterTests(unittest.TestCase):
    def call(self, scenario, **fields):
        tests = Path(__file__).resolve().parent
        adapter = tests.parent / "linkedin_mirror" / "wordpress.php"
        result = subprocess.run(
            ["php", "-d", f"auto_prepend_file={tests / 'wordpress_adapter_stubs.php'}", str(adapter)],
            input=json.dumps(
                {"urn": "urn:li:share:1000000000000000000", "slug": "linkedin-share-1000000000000000000", **fields}
            ),
            text=True,
            capture_output=True,
            check=True,
            env={**os.environ, "LM_TEST_CASE": scenario},
        )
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
