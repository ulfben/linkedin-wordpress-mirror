import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from linkedin_mirror.wordpress import JSON_MARKER, WordPress, WordPressError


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
        return json.loads(result.stdout.rsplit(JSON_MARKER, 1)[1])

    def test_create_draft_uses_a_placeholder_until_it_is_complete(self):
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

    def test_find_post_by_slug_treats_a_finished_legacy_draft_as_complete(self):
        self.assertEqual(self.call("slug", action="find_post"), {"id": 42, "complete": True})

    def test_find_post_by_attribution_content_treats_a_finished_legacy_draft_as_complete(self):
        self.assertEqual(self.call("content", action="find_post"), {"id": 42, "complete": True})

    def test_find_post_recognises_an_interrupted_insert(self):
        self.assertEqual(self.call("interrupted", action="find_post"), {"id": 42, "complete": False})

    def test_find_post_treats_a_published_legacy_import_as_complete(self):
        self.assertEqual(self.call("published_legacy", action="find_post"), {"id": 42, "complete": True})

    def test_find_post_treats_a_pending_import_as_complete(self):
        self.assertEqual(self.call("pending", action="find_post"), {"id": 42, "complete": True})

    def test_create_draft_leaves_a_pending_import_untouched(self):
        self.assertEqual(
            self.call(
                "pending",
                action="create_draft",
                title="A readable title",
                content="Example",
                date_gmt="2023-08-03 12:30:00",
                author=1,
                category=0,
                tag=0,
                featured_id=None,
            ),
            {"id": 42},
        )

    def test_doctor_reports_the_configured_ids_and_uploads(self):
        self.assertEqual(
            self.call("doctor", action="doctor", author=1, category=2, tag=3),
            {"author": 1, "category": 2, "tag": 3, "uploads": True},
        )
        self.assertEqual(
            self.call("doctor", action="doctor", author=0, category=0, tag=0),
            {"author": 0, "category": 0, "tag": 0, "uploads": True},
        )

    def test_doctor_reports_a_missing_term_and_unwritable_uploads(self):
        self.assertEqual(
            self.call("missing_term", action="doctor", author=1, category=2, tag=3),
            {"author": 1, "category": 0, "tag": 0, "uploads": True},
        )
        self.assertEqual(
            self.call("no_uploads", action="doctor", author=1, category=2, tag=3),
            {"author": 1, "category": 2, "tag": 3, "uploads": False},
        )
        self.assertEqual(
            self.call("unwritable_uploads", action="doctor", author=1, category=2, tag=3),
            {"author": 1, "category": 2, "tag": 3, "uploads": False},
        )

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

    def test_find_post_skips_a_candidate_deleted_during_the_check(self):
        self.assertEqual(self.call("deleted", action="find_post"), {"id": 42, "complete": False})

    def test_find_post_refuses_duplicates(self):
        result = self.run_adapter("duplicate", action="find_post")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Multiple WordPress posts match this LinkedIn source", result.stderr)

    def test_find_post_refuses_duplicate_attribution_content(self):
        result = self.run_adapter("content_duplicate", action="find_post")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Multiple WordPress posts match this LinkedIn source", result.stderr)

    def test_reconcile_returns_post_states_and_omits_missing_ids(self):
        self.assertEqual(
            self.call("deleted", action="reconcile", ids=[42, 43]),
            {
                "posts": [
                    {
                        "id": 42,
                        "status": "draft",
                        "source": "urn:li:share:1000000000000000000",
                    }
                ],
                "sources": [],
                "imports": [],
                "next_id": None,
            },
        )

    def test_reconcile_lists_sources_and_finished_imports(self):
        self.assertEqual(
            self.call(
                "reconcile_sources",
                action="reconcile",
                urns=["urn:li:share:1000000000000000000"],
            )["sources"],
            [
                {
                    "urn": "urn:li:share:1000000000000000000",
                    "id": 42,
                    "status": "pending",
                }
            ],
        )
        self.assertEqual(
            self.call("reconcile_imports", action="reconcile", after_id=0, limit=100)["imports"],
            [
                {"id": 42, "urn": "urn:li:share:1000000000000000000"},
                {"id": 43, "urn": "urn:li:share:1000000000000000003"},
            ],
        )


class WordPressCommandTests(unittest.TestCase):
    def fake_wp(self, directory, body):
        script = Path(directory) / "wp"
        script.write_text(f"#!{sys.executable}\nimport sys\nsys.stdin.read()\n{body}", encoding="utf-8")
        script.chmod(0o755)
        return WordPress("/tmp/wordpress", 1, 0, 0, wp=str(script))

    def test_output_before_the_marker_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = self.fake_wp(
                directory,
                f"print('Warning: a plugin printed a notice')\nprint({JSON_MARKER!r})\nprint('{{\"id\": 12}}')\n",
            )
            self.assertEqual(adapter.call("find_post", urn="urn:li:share:1", slug="example"), {"id": 12})

    def test_failure_reports_the_operation_and_first_stderr_line(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = self.fake_wp(
                directory,
                "print('Error: could not connect to WordPress', file=sys.stderr)\n"
                "print('Second line is not part of the message', file=sys.stderr)\n"
                "raise SystemExit(2)\n",
            )
            with self.assertRaises(WordPressError) as caught:
                adapter.call("create_draft", urn="urn:li:share:1")
            self.assertIn("create_draft", str(caught.exception))
            self.assertIn("could not connect to WordPress", str(caught.exception))
            self.assertNotIn("Second line", str(caught.exception))
