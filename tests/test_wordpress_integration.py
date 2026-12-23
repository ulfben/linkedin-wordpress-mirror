import base64
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from linkedin_mirror.model import ImageRef, Post, parse_post
from linkedin_mirror.queue import Queue
from linkedin_mirror.reconcile import compare
from linkedin_mirror.render import Attachment, render_post
from linkedin_mirror.wordpress import WordPress, WordPressError
from linkedin_mirror.worker import process_one
from tests.test_queue import batch, image_batch
from tests.test_transform import ORG as TEST_ORG
from tests.test_transform import raw_post

WORDPRESS_PATH = os.environ.get("WORDPRESS_TEST_PATH")
WORDPRESS_REQUIRED = os.environ.get("WORDPRESS_TEST_REQUIRED", "").strip().lower() not in ("", "0", "false", "no")
FIXTURES = Path(__file__).resolve().parent / "fixtures"
GALLERY_MARKER = "LINKEDIN-MIRROR-GALLERY-RAN"
BULK_EDIT_HELPER = Path(__file__).resolve().parent / "wordpress" / "bulk_edit_posts.php"
BULK_EDIT_MARKER = "--BULK-EDIT-JSON--"
SERVICE_USER = "linkedin-mirror"
EXTRA_GROUP = "www-data"
COMMAND = shutil.which("linkedin-wordpress-mirror")
SUDO = shutil.which("sudo")


def pending_slug(urn: str) -> str:
    return "linkedin-mirror-pending-" + hashlib.sha256(urn.encode()).hexdigest()[:20]


def wordpress_is_ready() -> bool:
    if not WORDPRESS_PATH or not shutil.which("wp"):
        return False
    try:
        result = subprocess.run(
            ["wp", f"--path={WORDPRESS_PATH}", "core", "is-installed"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False
    return result.returncode == 0


def command_is_ready() -> bool:
    if not COMMAND or not SUDO or os.geteuid() == 0:
        return False
    try:
        pwd.getpwnam(SERVICE_USER)
    except KeyError:
        return False
    return subprocess.run(["sudo", "-n", "true"], capture_output=True, check=False).returncode == 0


@unittest.skipUnless(
    wordpress_is_ready() or WORDPRESS_REQUIRED,
    "WORDPRESS_TEST_PATH is not set or WordPress/WP-CLI is unavailable; run tests/wordpress/run-local.sh or use CI",
)
class WordPressIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not wordpress_is_ready():
            raise AssertionError(
                "WORDPRESS_TEST_REQUIRED is set but WordPress is not available; "
                "set WORDPRESS_TEST_PATH to an installed WordPress and put wp on PATH"
            )
        cls.path = str(Path(WORDPRESS_PATH or "").resolve())
        mu_plugins = Path(cls.path) / "wp-content" / "mu-plugins"
        mu_plugins.mkdir(parents=True, exist_ok=True)
        cls.mu_plugin = mu_plugins / "linkedin-mirror-test-shortcode.php"
        cls.mu_plugin.write_text(
            "<?php\n"
            "add_action('init', static function () {\n"
            "    add_shortcode('gallery', static fn() => 'LINKEDIN-MIRROR-GALLERY-RAN');\n"
            "}, 99);\n",
            encoding="utf-8",
        )
        cls.author = int(cls.wp("user", "get", "admin", "--field=ID").stdout.strip())
        cls.category = int(cls.wp("option", "get", "default_category").stdout.strip())
        cls.tag = int(cls.wp("term", "create", "post_tag", f"lm-integration-{time.time_ns()}", "--porcelain").stdout)
        original_timezone = cls.wp("option", "get", "timezone_string", check=False)
        original_offset = cls.wp("option", "get", "gmt_offset", check=False)
        original_permalinks = cls.wp("option", "get", "permalink_structure", check=False)
        cls.original_timezone = original_timezone.stdout.strip() if original_timezone.returncode == 0 else ""
        cls.original_offset = original_offset.stdout.strip() if original_offset.returncode == 0 else "0"
        cls.original_permalinks = original_permalinks.stdout.strip() if original_permalinks.returncode == 0 else ""
        cls.wp("option", "update", "timezone_string", "Asia/Tokyo")
        cls.wp("option", "update", "gmt_offset", "9")
        cls.wp("option", "update", "permalink_structure", "/%postname%/")
        cls.wp("rewrite", "flush")
        cls.adapter = WordPress(cls.path, cls.author, cls.category, cls.tag)

    @classmethod
    def tearDownClass(cls):
        cls.wp("term", "delete", "post_tag", str(cls.tag), check=False)
        cls.mu_plugin.unlink(missing_ok=True)
        cls.wp("option", "update", "timezone_string", cls.original_timezone, check=False)
        cls.wp("option", "update", "gmt_offset", cls.original_offset, check=False)
        cls.wp("option", "update", "permalink_structure", cls.original_permalinks, check=False)
        cls.wp("rewrite", "flush", check=False)

    @classmethod
    def wp(cls, *args, check=True):
        result = subprocess.run(
            ["wp", f"--path={cls.path}", *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise AssertionError(f"wp {' '.join(args)} failed: {result.stderr.strip()}")
        return result

    def setUp(self):
        self.suffix = str(time.time_ns())
        self.urn = f"urn:li:share:{self.suffix}"
        self.created_posts = []

    def tearDown(self):
        for post_id in reversed(self.created_posts):
            self.wp("post", "delete", str(post_id), "--force", check=False)

    def make_post(self, commentary, images=(), urn=None):
        return Post(urn or self.urn, commentary, datetime(2022, 11, 27, 11, 20, 30, tzinfo=UTC), tuple(images))

    def create_post(self, content, *, status="draft", title="Integration post", slug=None):
        result = self.wp(
            "post",
            "create",
            "--post_type=post",
            f"--post_status={status}",
            f"--post_title={title}",
            f"--post_content={content}",
            *([f"--post_name={slug}"] if slug else []),
            "--porcelain",
        )
        post_id = int(result.stdout.strip())
        self.created_posts.append(post_id)
        return post_id

    def create_backdated_post(self, *, status, title, local_date, gmt_date, urn):
        result = self.wp(
            "post",
            "create",
            "--post_type=post",
            f"--post_status={status}",
            f"--post_title={title}",
            f"--post_date={local_date}",
            f"--post_date_gmt={gmt_date}",
            "--meta_input=" + json.dumps({"_linkedin_mirror_source": urn, "_linkedin_mirror_complete": "1"}),
            "--porcelain",
        )
        post_id = int(result.stdout.strip())
        self.created_posts.append(post_id)
        return post_id

    def bulk_edit(self, post_ids, status):
        request = {
            "admin": self.author,
            "data": {
                "action": "edit",
                "post_type": "post",
                "post_status": "all",
                "post": [int(post_id) for post_id in post_ids],
                "_status": status,
                "bulk_edit": "Update",
            },
        }
        encoded = base64.b64encode(json.dumps(request).encode()).decode()
        result = self.wp("eval-file", str(BULK_EDIT_HELPER), encoded)
        return json.loads(result.stdout.rsplit(BULK_EDIT_MARKER, 1)[1])

    def field(self, post_id, field):
        return self.wp("post", "get", str(post_id), f"--field={field}").stdout.strip()

    def blocks(self, post_id):
        result = self.wp(
            "eval",
            f"echo wp_json_encode(parse_blocks(get_post_field('post_content', {post_id})));",
        )
        return [block for block in json.loads(result.stdout) if block["blockName"] or block["innerHTML"].strip()]

    def term_ids(self, post_id, taxonomy):
        return {
            int(value)
            for value in self.wp("post", "term", "list", str(post_id), taxonomy, "--field=term_id").stdout.split()
        }

    def fixture_copy(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = directory / "tiny.png"
        shutil.copyfile(FIXTURES / "tiny.png", path)
        return path

    def test_bulk_publishing_keeps_a_pending_review_imports_date_and_resets_a_draft(self):
        installed_plugins = {plugin["name"] for plugin in json.loads(self.wp("plugin", "list", "--format=json").stdout)}
        self.assertNotIn(
            "linkedin-mirror-dates",
            installed_plugins,
            "The WordPress date tests must run without the LinkedIn Mirror Dates plugin installed.",
        )

        local_date = "2021-03-04 12:04:05"
        gmt_date = "2021-03-04 03:04:05"
        pending_title = f"Pending import {self.suffix}"
        draft_title = f"Draft import {self.suffix}"
        pending_id = self.create_backdated_post(
            status="pending",
            title=pending_title,
            local_date=local_date,
            gmt_date=gmt_date,
            urn=f"urn:li:share:{int(self.suffix) + 10}",
        )
        draft_id = self.create_backdated_post(
            status="draft",
            title=draft_title,
            local_date=local_date,
            gmt_date=gmt_date,
            urn=f"urn:li:share:{int(self.suffix) + 11}",
        )
        self.assertEqual(self.field(pending_id, "post_name"), "")
        self.assertEqual(self.field(draft_id, "post_name"), "")

        before = datetime.now(UTC).replace(microsecond=0)
        result = self.bulk_edit([pending_id, draft_id], "publish")
        after = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=2)
        self.assertEqual(result, {"updated": [pending_id, draft_id], "skipped": [], "locked": []})

        self.assertEqual(self.field(pending_id, "post_status"), "publish")
        self.assertEqual(
            self.field(pending_id, "post_date"),
            local_date,
            "Bulk publishing a Pending Review post reset its local date: "
            "bulk publishing no longer keeps the original dates.",
        )
        self.assertEqual(
            self.field(pending_id, "post_date_gmt"),
            gmt_date,
            "Bulk publishing a Pending Review post reset its GMT date: "
            "bulk publishing no longer keeps the original dates.",
        )
        expected_slug = f"pending-import-{self.suffix}"
        self.assertEqual(
            self.field(pending_id, "post_name"),
            expected_slug,
            "Bulk publishing a Pending Review post with an empty slug did not make a permalink from its title.",
        )
        permalink = self.wp("eval", f"echo get_permalink({pending_id});").stdout.strip()
        self.assertIn(f"/{expected_slug}/", permalink)

        self.assertEqual(self.field(draft_id, "post_status"), "publish")
        draft_date_gmt = datetime.strptime(self.field(draft_id, "post_date_gmt"), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=UTC
        )
        self.assertGreaterEqual(
            draft_date_gmt,
            before,
            "Bulk publishing a Draft did not reset its date to now, so the date test is no longer "
            "proving that bulk publishing keeps original dates only for Pending Review posts.",
        )
        self.assertLessEqual(
            draft_date_gmt,
            after,
            "Bulk publishing a Draft did not reset its date to now, so the date test is no longer "
            "proving that bulk publishing keeps original dates only for Pending Review posts.",
        )

    def test_bulk_editing_a_draft_to_pending_review_keeps_its_date_through_publication(self):
        local_date = "2021-03-04 12:04:05"
        gmt_date = "2021-03-04 03:04:05"
        title = f"Finished draft {self.suffix}"
        draft_id = self.create_backdated_post(
            status="draft",
            title=title,
            local_date=local_date,
            gmt_date=gmt_date,
            urn=f"urn:li:share:{int(self.suffix) + 12}",
        )
        self.assertEqual(self.field(draft_id, "post_name"), "")

        pending_result = self.bulk_edit([draft_id], "pending")
        self.assertEqual(pending_result, {"updated": [draft_id], "skipped": [], "locked": []})
        self.assertEqual(self.field(draft_id, "post_status"), "pending")
        self.assertEqual(
            self.field(draft_id, "post_date"),
            local_date,
            "Bulk editing a Draft to Pending Review reset its local date: "
            "bulk publishing no longer keeps the original dates.",
        )
        self.assertEqual(
            self.field(draft_id, "post_date_gmt"),
            gmt_date,
            "Bulk editing a Draft to Pending Review reset its GMT date: "
            "bulk publishing no longer keeps the original dates.",
        )
        self.assertEqual(self.field(draft_id, "post_name"), "")

        publish_result = self.bulk_edit([draft_id], "publish")
        self.assertEqual(publish_result, {"updated": [draft_id], "skipped": [], "locked": []})
        self.assertEqual(self.field(draft_id, "post_status"), "publish")
        self.assertEqual(
            self.field(draft_id, "post_date"),
            local_date,
            "Bulk publishing a post moved to Pending Review reset its local date: "
            "bulk publishing no longer keeps the original dates.",
        )
        self.assertEqual(
            self.field(draft_id, "post_date_gmt"),
            gmt_date,
            "Bulk publishing a post moved to Pending Review reset its GMT date: "
            "bulk publishing no longer keeps the original dates.",
        )
        self.assertEqual(self.field(draft_id, "post_name"), f"finished-draft-{self.suffix}")

    def test_draft_media_duplicate_lookup_and_shortcode_escaping(self):
        image = ImageRef(f"urn:li:image:Fixture{self.suffix}", "Try [gallery] in alt text")
        post = self.make_post(
            "Try [gallery] in the post text.\n\nRead https://example.test/[gallery] for more.",
            (image,),
        )

        attachment = self.adapter.import_image(post, image, 1, self.fixture_copy(), "png")
        self.created_posts.append(attachment.id)
        self.assertEqual(self.adapter.find_image(post, image, 1).id, attachment.id)

        title, content, featured = render_post(post, [attachment], resolver=lambda url: (url, url))
        self.assertEqual(featured, attachment.id)
        self.assertIn('href="https://example.test/%5Bgallery%5D"', content)
        self.assertIn('alt="Try &#91;gallery&#93; in alt text"', content)
        draft_id = self.adapter.create_draft(post, title, content, featured)
        self.created_posts.append(draft_id)

        bracketed = Attachment(image.urn, attachment.id, "https://example.test/[gallery].png?x=1&y=2")
        _, bracketed_content, _ = render_post(post, [bracketed])
        bracketed_id = self.adapter.create_draft(
            self.make_post("A bracketed media URL.", urn=f"{self.urn}1"),
            "Bracketed media URL",
            bracketed_content,
            attachment.id,
        )
        self.created_posts.append(bracketed_id)

        self.assertEqual(self.field(draft_id, "post_title"), title)
        self.assertEqual(self.field(draft_id, "post_status"), "pending")
        self.assertEqual(self.field(draft_id, "post_date"), "2022-11-27 20:20:30")
        self.assertEqual(self.field(draft_id, "post_date_gmt"), "2022-11-27 11:20:30")
        self.assertNotEqual(self.field(draft_id, "post_modified"), "2022-11-27 20:20:30")
        self.assertNotEqual(self.field(draft_id, "post_modified_gmt"), "2022-11-27 11:20:30")
        self.assertEqual(int(self.field(draft_id, "post_author")), self.author)
        self.assertEqual(self.term_ids(draft_id, "category"), {self.category})
        self.assertEqual(self.term_ids(draft_id, "post_tag"), {self.tag})
        self.assertEqual(int(self.wp("post", "meta", "get", str(draft_id), "_thumbnail_id").stdout), attachment.id)
        self.assertEqual(
            self.wp("post", "meta", "get", str(draft_id), "_linkedin_mirror_source").stdout.strip(), self.urn
        )
        self.assertEqual(self.wp("post", "meta", "get", str(draft_id), "_linkedin_mirror_complete").stdout.strip(), "1")
        self.assertEqual(self.field(draft_id, "post_name"), "")
        self.assertEqual(self.adapter.find_post(post), draft_id)
        self.assertEqual(self.adapter.import_image(post, image, 1, self.fixture_copy(), "png").id, attachment.id)
        count = self.wp(
            "post",
            "list",
            "--post_type=attachment",
            "--meta_key=_linkedin_mirror_image_source",
            f"--meta_value={image.urn}",
            "--format=count",
        ).stdout.strip()
        self.assertEqual(count, "1")

        probe = self.wp("eval", "echo do_shortcode('[gallery]');")
        self.assertEqual(probe.stdout.strip(), GALLERY_MARKER)
        rendered = self.wp("eval", f"echo do_shortcode(get_post_field('post_content', {draft_id}));")
        self.assertNotIn(GALLERY_MARKER, rendered.stdout)
        self.assertIn("&#91;gallery&#93;", rendered.stdout)
        bracketed_rendered = self.wp("eval", f"echo do_shortcode(get_post_field('post_content', {bracketed_id}));")
        self.assertNotIn(GALLERY_MARKER, bracketed_rendered.stdout)
        self.assertIn("%5Bgallery%5D.png?x=1&amp;y=2", bracketed_rendered.stdout)

    def test_published_import_gets_its_permalink_from_the_title(self):
        title = f"Readable title {self.suffix}"
        post = self.make_post(title)
        _, content, featured = render_post(post, [])
        draft_id = self.adapter.create_draft(post, title, content, featured)
        self.created_posts.append(draft_id)
        self.wp("post", "update", str(draft_id), "--post_status=publish")
        self.assertEqual(self.field(draft_id, "post_name"), f"readable-title-{self.suffix}")
        self.assertEqual(self.adapter.find_post(post), draft_id)

    def test_interrupted_insert_is_completed_on_the_next_run(self):
        image = ImageRef(f"urn:li:image:Repair{self.suffix}", "Tiny fixture")
        post = self.make_post("An interrupted import.", (image,))
        title, content, _ = render_post(self.make_post("An interrupted import."), [])
        placeholder = pending_slug(post.urn)
        draft_id = self.create_post(content, title="Interrupted import", slug=placeholder)
        self.wp("post", "meta", "add", str(draft_id), "_linkedin_mirror_source", post.urn)

        self.assertEqual(
            self.adapter.call("find_post", urn=post.urn, slug=post.slug),
            {"id": draft_id, "complete": False},
        )
        self.assertIsNone(self.adapter.find_post(post))

        attachment = self.adapter.import_image(post, image, 1, self.fixture_copy(), "png")
        self.created_posts.append(attachment.id)
        title, content, featured = render_post(post, [attachment], resolver=lambda url: (url, url))
        repaired_id = self.adapter.create_draft(post, title, content, featured)

        self.assertEqual(repaired_id, draft_id)
        self.assertEqual(self.field(repaired_id, "post_title"), title)
        self.assertEqual(self.field(repaired_id, "post_status"), "pending")
        self.assertEqual(self.field(repaired_id, "post_date"), "2022-11-27 20:20:30")
        self.assertEqual(self.field(repaired_id, "post_date_gmt"), "2022-11-27 11:20:30")
        self.assertEqual(self.field(repaired_id, "post_name"), "")
        self.assertEqual(self.term_ids(repaired_id, "category"), {self.category})
        self.assertEqual(self.term_ids(repaired_id, "post_tag"), {self.tag})
        self.assertEqual(int(self.wp("post", "meta", "get", str(repaired_id), "_thumbnail_id").stdout), attachment.id)
        self.assertEqual(
            self.wp("post", "meta", "get", str(repaired_id), "_linkedin_mirror_source").stdout.strip(), post.urn
        )
        self.assertEqual(
            self.wp("post", "meta", "get", str(repaired_id), "_linkedin_mirror_complete").stdout.strip(), "1"
        )
        self.assertEqual(
            self.wp(
                "post",
                "list",
                "--post_type=post",
                "--meta_key=_linkedin_mirror_source",
                f"--meta_value={post.urn}",
                "--format=count",
            ).stdout.strip(),
            "1",
        )
        self.assertEqual(
            self.wp(
                "post",
                "list",
                "--post_type=attachment",
                "--meta_key=_linkedin_mirror_image_source",
                f"--meta_value={image.urn}",
                "--format=count",
            ).stdout.strip(),
            "1",
        )

    def test_importing_a_reshare_marks_it_for_review(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        queue = Queue(state / "queue.sqlite3", TEST_ORG)
        commentary = "A partner has news worth sharing with our readers.\n\n" + ("More details about the work. " * 8)
        raw = raw_post(
            self.urn,
            commentary=commentary,
            reshareContext={"parent": "urn:li:share:5", "root": "urn:li:share:5"},
        )
        post = parse_post(raw, TEST_ORG)
        self.assertTrue(post.is_reshare)
        source_url = f"https://www.linkedin.com/feed/update/{self.urn}/"
        self.create_post(
            f'<!-- wp:paragraph --><p>Read <a href="{source_url}">this reshare</a>.</p><!-- /wp:paragraph -->\n\n'
            "<!-- wp:paragraph --><p>An unrelated post.</p><!-- /wp:paragraph -->",
            status="publish",
            title="Unrelated link to a reshare",
        )
        self.assertIsNone(self.adapter.find_post(post))

        prepared = queue.prepare(batch(raw))
        self.assertEqual((prepared["accepted"], prepared["skipped"]), (1, 0))
        self.assertTrue(process_one(queue, self.adapter, state))
        with queue.connect() as db:
            job = dict(db.execute("SELECT state, wp_id FROM jobs WHERE urn=?", (self.urn,)).fetchone())
        self.assertEqual(job["state"], "imported")
        wp_id = job["wp_id"]
        self.created_posts.append(wp_id)

        title = f"Reshare: {commentary.splitlines()[0]}"
        self.assertEqual(self.field(wp_id, "post_status"), "pending")
        self.assertEqual(self.field(wp_id, "post_title"), title)
        self.assertEqual(self.field(wp_id, "post_date"), "2022-11-27 21:00:30")
        self.assertEqual(self.field(wp_id, "post_date_gmt"), "2022-11-27 12:00:30")
        self.assertEqual(int(self.field(wp_id, "post_author")), self.author)
        self.assertEqual(self.term_ids(wp_id, "category"), {self.category})
        self.assertEqual(self.term_ids(wp_id, "post_tag"), {self.tag})
        blocks = self.blocks(wp_id)
        first, last = blocks[0], blocks[-1]
        self.assertEqual(first["blockName"], "core/paragraph")
        self.assertIn(f'href="{source_url}"', first["innerHTML"])
        self.assertEqual(
            re.sub(r"<[^>]+>", "", first["innerHTML"]).strip(),
            'Reshare: see the shared post on LinkedIn. Remove this line and "Reshare:" in the title before publishing.',
        )
        self.assertEqual(last["blockName"], "core/paragraph")
        self.assertIn("Originally posted on LinkedIn", last["innerHTML"])
        self.assertIn(f'href="{source_url}"', last["innerHTML"])
        self.assertEqual(self.adapter.find_post(post), wp_id)

        def matching_posts(status):
            return self.wp(
                "post",
                "list",
                "--post_type=post",
                f"--post_status={status}",
                "--meta_key=_linkedin_mirror_source",
                f"--meta_value={self.urn}",
                "--format=count",
            ).stdout.strip()

        prepared = queue.prepare(batch(raw))
        self.assertEqual((prepared["accepted"], prepared["duplicates"], prepared["skipped"]), (0, 1, 0))
        self.assertFalse(process_one(queue, self.adapter, state))
        self.assertEqual(matching_posts("pending,draft,publish,future,private,trash"), "1")

        self.wp("post", "delete", str(wp_id))
        prepared = queue.prepare(batch(raw))
        self.assertEqual((prepared["accepted"], prepared["duplicates"], prepared["skipped"]), (0, 1, 0))
        self.assertFalse(process_one(queue, self.adapter, state))
        self.assertEqual(matching_posts("pending,draft,publish,future,private"), "0")
        self.assertEqual(matching_posts("trash"), "1")

    def test_interrupted_reshare_import_is_repaired_in_place(self):
        commentary = "An interrupted reshare with its own news.\n\n" + ("More details. " * 20)
        raw = raw_post(
            self.urn,
            commentary=commentary,
            reshareContext={"parent": "urn:li:share:5", "root": "urn:li:share:5"},
        )
        post = parse_post(raw, TEST_ORG)
        title, content, _ = render_post(post, [])
        draft_id = self.create_post(content, title=title, slug=pending_slug(post.urn))
        self.wp("post", "meta", "add", str(draft_id), "_linkedin_mirror_source", post.urn)
        self.assertEqual(
            self.adapter.call("find_post", urn=post.urn, slug=post.slug),
            {"id": draft_id, "complete": False},
        )
        self.assertIsNone(self.adapter.find_post(post))

        repaired_id = self.adapter.create_draft(post, title, content, None)
        self.assertEqual(repaired_id, draft_id)
        self.assertEqual(self.field(draft_id, "post_status"), "pending")
        self.assertEqual(self.field(draft_id, "post_title"), title)
        self.assertEqual(self.adapter.find_post(post), draft_id)
        count = self.wp(
            "post",
            "list",
            "--post_type=post",
            "--post_status=pending,draft,publish,future,private,trash",
            "--meta_key=_linkedin_mirror_source",
            f"--meta_value={self.urn}",
            "--format=count",
        ).stdout.strip()
        self.assertEqual(count, "1")

    def test_attribution_only_draft_is_legacy_and_untouched(self):
        post = self.make_post("A draft someone started by hand.")
        _, content, _ = render_post(post, [])
        draft_id = self.create_post(content, title="Somebody else's draft")
        edited_title = "Edited by hand"
        edited_content = content.replace("A draft someone started by hand.", "Edited by hand.")
        self.wp(
            "post",
            "update",
            str(draft_id),
            f"--post_title={edited_title}",
            f"--post_content={edited_content}",
        )

        self.assertEqual(
            self.adapter.call("find_post", urn=post.urn, slug=post.slug),
            {"id": draft_id, "complete": True},
        )
        self.assertEqual(self.adapter.find_post(post), draft_id)
        self.assertEqual(
            self.adapter.create_draft(post, "A different title", "A different body", None),
            draft_id,
        )
        self.assertEqual(self.field(draft_id, "post_title"), edited_title)
        self.assertEqual(self.field(draft_id, "post_content"), edited_content)

    def test_published_legacy_import_is_found_and_untouched(self):
        post = self.make_post("Published legacy import.", urn=f"{self.urn}1")
        _, content, _ = render_post(post, [])
        post_id = self.create_post(content, status="publish", title="Published legacy import")

        self.assertEqual(
            self.adapter.call("find_post", urn=post.urn, slug=post.slug),
            {"id": post_id, "complete": True},
        )
        self.assertEqual(self.adapter.find_post(post), post_id)
        self.assertEqual(
            self.adapter.create_draft(post, "A different title", "A different body", None),
            post_id,
        )
        self.assertEqual(self.field(post_id, "post_title"), "Published legacy import")

    def test_doctor_reports_the_configured_site(self):
        self.assertEqual(
            self.adapter.doctor(),
            {"author": self.author, "category": self.category, "tag": self.tag, "uploads": True},
        )

    def test_find_post_checks_every_content_match(self):
        source_url = f"https://www.linkedin.com/feed/update/{self.urn}/"
        mention = f'<!-- wp:paragraph --><p>See <a href="{source_url}">this update</a>.</p><!-- /wp:paragraph -->'
        first_id = self.create_post(mention, title="Unrelated draft one")
        self.create_post(mention, title="Unrelated draft two")

        import_post = self.make_post("The genuine legacy import.")
        _, import_content, _ = render_post(import_post, [])
        import_id = self.create_post(import_content, status="publish", title="Genuine legacy import")

        self.assertEqual(
            self.adapter.call("find_post", urn=import_post.urn, slug=import_post.slug),
            {"id": import_id, "complete": True},
        )

        self.wp("post", "delete", str(first_id), "--force")
        self.assertEqual(
            self.adapter.call("find_post", urn=import_post.urn, slug=import_post.slug),
            {"id": import_id, "complete": True},
        )

    def test_find_post_refuses_two_matching_legacy_imports(self):
        first = self.make_post("First legacy import.")
        second = self.make_post("Second legacy import.")
        for post, title in ((first, "First legacy import"), (second, "Second legacy import")):
            _, content, _ = render_post(post, [])
            self.create_post(content, status="publish", title=title)

        with self.assertRaises(WordPressError) as caught:
            self.adapter.call("find_post", urn=first.urn, slug=first.slug)
        self.assertIn("Multiple WordPress posts match this LinkedIn source", str(caught.exception))

    def test_find_image_uses_metadata_not_title(self):
        post = self.make_post("An image renamed after import.")
        image = ImageRef(f"urn:li:image:Renamed{self.suffix}", "Tiny fixture")
        attachment = self.adapter.import_image(post, image, 1, self.fixture_copy(), "png")
        self.created_posts.append(attachment.id)

        self.wp("post", "update", str(attachment.id), "--post_title=A different readable name")
        self.assertEqual(self.field(attachment.id, "post_title"), "A different readable name")

        found = self.adapter.find_image(post, image, 1)
        self.assertEqual(found.id, attachment.id)
        self.assertEqual(self.adapter.import_image(post, image, 1, self.fixture_copy(), "png").id, attachment.id)
        count = self.wp(
            "post",
            "list",
            "--post_type=attachment",
            "--meta_key=_linkedin_mirror_image_source",
            f"--meta_value={image.urn}",
            "--format=count",
        ).stdout.strip()
        self.assertEqual(count, "1")

    def test_deleted_attachment_is_reimported_with_one_source_record(self):
        post = self.make_post("An image whose attachment later disappeared.")
        image = ImageRef(f"urn:li:image:Deleted{self.suffix}", "Tiny fixture")
        attachment = self.adapter.import_image(post, image, 1, self.fixture_copy(), "png")
        self.assertEqual(self.adapter.find_image(post, image, 1).id, attachment.id)

        self.wp("post", "delete", str(attachment.id), "--force")
        self.assertIsNone(self.adapter.find_image(post, image, 1))

        replacement = self.adapter.import_image(post, image, 1, self.fixture_copy(), "png")
        self.created_posts.append(replacement.id)
        self.assertNotEqual(replacement.id, attachment.id)
        self.assertEqual(self.adapter.find_image(post, image, 1).id, replacement.id)
        count = self.wp(
            "post",
            "list",
            "--post_type=attachment",
            "--meta_key=_linkedin_mirror_image_source",
            f"--meta_value={image.urn}",
            "--format=count",
        ).stdout.strip()
        self.assertEqual(count, "1")

    def fixture_download(self, url, directory):
        path = Path(directory) / "image.png"
        shutil.copyfile(FIXTURES / "tiny.png", path)
        return path, "png"

    def test_requested_deleted_import_becomes_a_new_pending_import_without_a_duplicate_image(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        queue = Queue(state / "queue.sqlite3", TEST_ORG)
        image = ImageRef(f"urn:li:image:Reimport{self.suffix}", "Tiny fixture")
        post = self.make_post("An import that later disappears.", (image,))
        raw = raw_post(post.urn, commentary=post.commentary, images=(image.urn,))

        queue.prepare(batch(raw))
        queue.supply_images(image_batch(image.urn))
        self.assertTrue(process_one(queue, self.adapter, state, downloader=self.fixture_download))
        with queue.connect() as db:
            first = dict(db.execute("SELECT state, wp_id FROM jobs WHERE urn=?", (post.urn,)).fetchone())
        self.assertEqual(first["state"], "imported")
        self.created_posts.append(first["wp_id"])
        attachment = self.adapter.find_image(post, image, 1)
        self.assertIsNotNone(attachment)
        self.created_posts.append(attachment.id)
        self.wp("post", "delete", str(first["wp_id"]), "--force")

        queue.request(post.urn)
        prepared = queue.prepare({"requested_ids": [post.urn], "response": batch(raw)})
        self.assertEqual(prepared["accepted"], 1)
        queue.supply_images(image_batch(image.urn))
        self.assertTrue(process_one(queue, self.adapter, state, downloader=self.fixture_download))

        with queue.connect() as db:
            second = dict(db.execute("SELECT state, wp_id FROM jobs WHERE urn=?", (post.urn,)).fetchone())
        self.assertEqual(second["state"], "imported")
        self.assertNotEqual(second["wp_id"], first["wp_id"])
        self.created_posts.append(second["wp_id"])
        self.assertEqual(self.field(second["wp_id"], "post_status"), "pending")
        self.assertEqual(self.adapter.find_image(post, image, 1).id, attachment.id)
        count = self.wp(
            "post",
            "list",
            "--post_type=attachment",
            "--meta_key=_linkedin_mirror_image_source",
            f"--meta_value={image.urn}",
            "--format=count",
        ).stdout.strip()
        self.assertEqual(count, "1")
        self.assertEqual(queue.status()["counts"], {"imported": 1})

    def test_reconcile_finds_one_of_each_difference_and_changes_nothing(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        queue = Queue(state / "queue.sqlite3", TEST_ORG)
        base = int(self.suffix)
        urns = [f"urn:li:share:{base + index}" for index in range(1, 6)]

        def create_and_queue(urn, commentary):
            post = self.make_post(commentary, urn=urn)
            title, content, featured = render_post(post, [])
            wp_id = self.adapter.create_draft(post, title, content, featured)
            self.created_posts.append(wp_id)
            queue.prepare(batch(raw_post(urn, commentary=commentary)))
            queue.finish(urn, wp_id)
            return post, wp_id

        _, missing_id = create_and_queue(urns[0], "This draft is deleted.")
        _, trashed_id = create_and_queue(urns[1], "This draft is trashed.")
        _, reassigned_id = create_and_queue(urns[2], "This draft changes source.")
        _, present_id = create_and_queue(urns[3], "This draft stays known.")
        unknown_post = self.make_post("This import is not in the queue.", urn=urns[4])
        unknown_title, unknown_content, unknown_featured = render_post(unknown_post, [])
        unknown_id = self.adapter.create_draft(unknown_post, unknown_title, unknown_content, unknown_featured)
        self.created_posts.append(unknown_id)

        self.wp("post", "delete", str(missing_id), "--force")
        self.wp("post", "delete", str(trashed_id))
        replacement = f"urn:li:share:{base + 99}"
        self.wp("post", "meta", "update", str(reassigned_id), "_linkedin_mirror_source", replacement)

        def wordpress_snapshot():
            snapshot = {}
            for post_id in (missing_id, trashed_id, reassigned_id, present_id, unknown_id):
                status = self.wp("post", "get", str(post_id), "--field=post_status", check=False)
                if status.returncode != 0:
                    snapshot[post_id] = ("missing",)
                    continue
                snapshot[post_id] = (
                    status.stdout.strip(),
                    self.field(post_id, "post_title"),
                    self.field(post_id, "post_content"),
                    self.wp("post", "meta", "list", str(post_id), "--format=json").stdout,
                )
            return snapshot

        def queue_snapshot():
            with queue.connect() as db:
                return {
                    table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in ("jobs", "images", "seen_posts", "requests")
                }

        post_count = self.wp("post", "list", "--post_type=post", "--format=count").stdout.strip()
        self.assertEqual(self.field(present_id, "post_status"), "pending")
        before_wordpress = wordpress_snapshot()
        before_queue = queue_snapshot()

        report = compare(queue, self.adapter)

        self.assertEqual(report["counts"], {"missing": 1, "in_trash": 1, "reassigned": 1, "unknown_imports": 1})
        self.assertEqual(report["missing"], [{"urn": urns[0], "wp_id": missing_id}])
        self.assertEqual(report["in_trash"], [{"urn": urns[1], "wp_id": trashed_id}])
        self.assertEqual(
            report["reassigned"],
            [{"urn": urns[2], "wp_id": reassigned_id, "wordpress_source": replacement}],
        )
        self.assertEqual(report["unknown_imports"], [{"urn": urns[4], "wp_id": unknown_id}])
        self.assertEqual(wordpress_snapshot(), before_wordpress)
        self.assertEqual(queue_snapshot(), before_queue)
        self.assertEqual(self.wp("post", "list", "--post_type=post", "--format=count").stdout.strip(), post_count)

    @unittest.skipUnless(command_is_ready(), "needs sudo, the installed command and a service account")
    def test_sudo_doctor_reads_a_root_only_file_and_the_worker_group(self):
        settings_path = Path("/etc/linkedin-mirror/environment")
        if settings_path.exists():
            self.skipTest("the default settings file already exists")

        state = Path(tempfile.mkdtemp(prefix="linkedin-mirror-command-"))
        self.addCleanup(subprocess.run, ["sudo", "-n", "rm", "-rf", str(state)], check=False)
        self.sudo("chown", f"{SERVICE_USER}:{SERVICE_USER}", str(state))
        self.sudo("chmod", "700", str(state))

        self.sudo("install", "-d", "-m", "750", "-o", "root", "-g", "root", settings_path.parent)
        self.addCleanup(self.remove_settings, settings_path)

        wp_config = Path(self.path) / "wp-config.php"
        original = wp_config.stat()
        self.addCleanup(lambda: self.sudo("chown", f"{original.st_uid}:{original.st_gid}", str(wp_config)))
        self.addCleanup(lambda: self.sudo("chmod", f"{stat.S_IMODE(original.st_mode):o}", str(wp_config)))
        self.sudo("chown", f"root:{EXTRA_GROUP}", str(wp_config))
        self.sudo("chmod", "640", str(wp_config))

        uploads = Path(self.path) / "wp-content" / "uploads"
        self.sudo("chgrp", "-R", EXTRA_GROUP, str(uploads))
        self.sudo("chmod", "-R", "g+rwX", str(uploads))
        self.sudo("find", str(uploads), "-type", "d", "-exec", "chmod", "g+s", "{}", "+")

        values = {
            "LINKEDIN_ORGANIZATION_URN": "urn:li:organization:123",
            "MIRROR_TOKEN": "x" * 40,
            "MIRROR_STATE_DIR": str(state),
            "WORDPRESS_PATH": self.path,
            "WORDPRESS_AUTHOR_ID": str(self.author),
            "WORDPRESS_CATEGORY_ID": str(self.category),
            "WORDPRESS_TAG_ID": str(self.tag),
            "WP_CLI": shutil.which("wp") or "wp",
            "WP_CLI_CACHE_DIR": str(state / "wp-cli-cache"),
            "OMIT_TRAILING_PERSON_TAGS": "true",
            "MIRROR_USER": SERVICE_USER,
        }
        self.install_settings(settings_path, {**values, "MIRROR_GROUPS": EXTRA_GROUP})
        result = self.run_command("doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertTrue(lines, result.stderr)
        self.assertTrue(all(line.startswith("ok  ") for line in lines), result.stdout)

        self.install_settings(settings_path, values)
        failed = self.run_command("doctor")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("FAIL WordPress", failed.stdout)

    def sudo(self, *args):
        return subprocess.run(["sudo", "-n", *args], check=True, capture_output=True, text=True)

    def remove_settings(self, path):
        subprocess.run(["sudo", "-n", "rm", "-f", str(path)], check=False)
        subprocess.run(["sudo", "-n", "rmdir", "--ignore-fail-on-non-empty", str(path.parent)], check=False)

    def install_settings(self, destination, values):
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", prefix="linkedin-mirror-settings-", delete=False
        ) as handle:
            handle.write("".join(f"{name}={value}\n" for name, value in values.items()))
            staged = handle.name
        try:
            self.sudo("install", "-m", "600", "-o", "root", "-g", "root", staged, str(destination))
        finally:
            Path(staged).unlink(missing_ok=True)

    def run_command(self, *args):
        return subprocess.run(
            ["sudo", "-n", COMMAND or "linkedin-wordpress-mirror", *args],
            cwd="/",
            capture_output=True,
            text=True,
            check=False,
            timeout=180,
        )
