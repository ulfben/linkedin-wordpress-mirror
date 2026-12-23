import json
import multiprocessing
import os
import sqlite3
import sys
import time
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from linkedin_mirror import queue as queue_module
from linkedin_mirror.__main__ import build_app, main
from linkedin_mirror.media import valid_download_url
from linkedin_mirror.queue import Queue
from linkedin_mirror.render import Attachment
from linkedin_mirror.worker import process_one
from tests.test_transform import IMAGE, ORG, OTHER_ORG, URN, raw_post

BAD = "urn:li:share:1000000000000000002"

VERSION_3_SCHEMA = """
CREATE TABLE jobs (
    urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported','failed','blocked')),
    wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE images (
    post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
    position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
    attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
    unavailable_attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (post_urn, position)
);
CREATE INDEX images_urn ON images(urn);
PRAGMA user_version=3;
"""

VERSION_4_SCHEMA = VERSION_3_SCHEMA.replace(
    "PRAGMA user_version=3;",
    """
CREATE TABLE seen_posts (
    urn TEXT PRIMARY KEY,
    outcome TEXT NOT NULL CHECK (outcome IN ('rejected','skipped')),
    reason TEXT NOT NULL,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    seen INTEGER NOT NULL DEFAULT 1
);
PRAGMA user_version=4;
""",
)


def record_migration(log_path, target, migration):
    """Wrap a migration so a test can see how often it actually runs."""

    def wrapped(db):
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, f"{target}\n".encode())
        finally:
            os.close(fd)
        migration(db)

    return wrapped


def open_queue_in_process(path, ready, results, migration_log=None):
    if migration_log is not None:
        queue_module.MIGRATIONS = [
            (target, record_migration(migration_log, target, migration))
            for target, migration in queue_module.MIGRATIONS
        ]
    try:
        ready.wait()
        Queue(Path(path), ORG)
    except BaseException as exc:  # pragma: no cover - reported through results
        results.put(f"{type(exc).__name__}: {exc}")
    else:
        results.put(None)


def batch(*posts):
    return {"results": {post["id"]: post for post in posts}}


def reshare(urn=URN, commentary="A reshare"):
    return raw_post(
        urn,
        commentary=commentary,
        reshareContext={"parent": "urn:li:share:5", "root": "urn:li:share:5"},
    )


def bridge_call(app, token, method, path, body=None, content_type="application/json", content_length=None):
    raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    status = []
    result = app(
        {
            "HTTP_AUTHORIZATION": "Bearer " + token,
            "REQUEST_METHOD": method,
            "PATH_INFO": path,
            "CONTENT_TYPE": content_type,
            "CONTENT_LENGTH": str(len(raw) if content_length is None else content_length),
            "wsgi.input": BytesIO(raw),
        },
        lambda value, headers: status.append(value),
    )
    return status[0], json.loads(b"".join(result))


def image_batch(urn=IMAGE, expires=None):
    return {
        "results": {
            urn: {
                "id": urn,
                "status": "AVAILABLE",
                "downloadUrl": "https://media.licdn.com/example.jpg?signature=test",
                "downloadUrlExpiresAt": expires or int(time.time() * 1000) + 3600000,
            }
        }
    }


class FakeWordPress:
    def __init__(self):
        self.posts = {}
        self.media = {}
        self.fail_once = False
        self.fail_always = False

    def find_post(self, post):
        return self.posts.get(post.urn)

    def find_image(self, post, image, position):
        return self.media.get((post.urn, position))

    def import_image(self, post, image, position, path, extension):
        attachment = Attachment(image.urn, 100 + len(self.media), f"https://example.test/{position}.{extension}")
        self.media[post.urn, position] = attachment
        return attachment

    def create_draft(self, post, title, content, featured):
        if self.fail_once or self.fail_always:
            self.fail_once = False
            raise RuntimeError("simulated WordPress failure")
        self.posts[post.urn] = 1000 + len(self.posts)
        return self.posts[post.urn]


def fake_download(url, directory):
    path = directory / "image.jpg"
    path.write_bytes(b"\xff\xd8\xff")
    return path, "jpg"


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.sqlite3", ORG)

    def tearDown(self):
        self.tmp.cleanup()

    def counts(self):
        return self.queue.status()["counts"]

    def test_state_directory_and_database_are_private_whatever_the_umask(self):
        previous = os.umask(0)
        try:
            queue = Queue(self.root / "state" / "queue.sqlite3", ORG)
        finally:
            os.umask(previous)
        self.assertEqual(queue.path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(queue.path.stat().st_mode & 0o777, 0o600)

    def _concurrent_open(self, path):
        log = self.root / "migrations.log"
        ctx = multiprocessing.get_context("fork")
        ready = ctx.Event()
        results = ctx.Queue()
        processes = [
            ctx.Process(target=open_queue_in_process, args=(str(path), ready, results, str(log))) for _ in range(2)
        ]
        for process in processes:
            process.start()
        # Hold the write lock until both processes have started, so both read
        # the old version before either can migrate. Without the version read
        # inside the lock, each then starts every migration from scratch.
        lock = sqlite3.connect(path, timeout=15)
        lock.execute("BEGIN IMMEDIATE")
        try:
            ready.set()
            time.sleep(0.4)
        finally:
            lock.commit()
            lock.close()
        for process in processes:
            process.join(20)
        errors = [results.get(timeout=2) for _ in processes]
        self.assertEqual([process.exitcode for process in processes], [0, 0])
        self.assertEqual(errors, [None, None])
        self.assertTrue(log.exists(), "no migration ran")
        return [line for line in log.read_text().splitlines() if line]

    def test_two_processes_opening_a_version_1_queue_migrate_once(self):
        path = self.root / "concurrent-v1.sqlite3"
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE jobs (
                urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported')),
                wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE images (
                post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
                position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
                attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
                PRIMARY KEY (post_urn, position)
            );
        """)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state) VALUES (?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "pending"),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url) VALUES (?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg"),
        )
        db.commit()
        db.close()

        self.assertEqual(self._concurrent_open(path), ["2", "3", "4", "5"])

        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, state, attempts FROM jobs")],
                [(URN, "pending", 0)],
            )
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, position FROM images")],
                [(IMAGE, 1)],
            )
        finally:
            db.close()

    def test_two_processes_opening_a_version_3_queue_keep_attempts_and_migrate_once(self):
        path = self.root / "concurrent-v3.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(VERSION_3_SCHEMA)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "failed", "import: RuntimeError", 0, 4),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url,unavailable_attempts) VALUES (?,?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg", 2),
        )
        db.commit()
        db.close()

        self.assertEqual(self._concurrent_open(path), ["4", "5"])

        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, state, attempts FROM jobs")],
                [(URN, "failed", 4)],
            )
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, unavailable_attempts FROM images")],
                [(IMAGE, 2)],
            )
        finally:
            db.close()

    def test_text_only_draft_and_dedup(self):
        self.assertEqual(self.queue.prepare(batch(raw_post()))["image_batches"], [])
        self.assertEqual(self.counts(), {"ready": 1})
        wp = FakeWordPress()
        self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertEqual(len(wp.posts), 1)
        self.assertEqual(self.counts(), {"imported": 1})
        self.assertEqual(self.queue.prepare(batch(raw_post()))["duplicates"], 1)
        self.assertFalse(process_one(self.queue, wp, self.root))
        with self.queue.connect() as db:
            self.assertIsNone(db.execute("SELECT payload FROM jobs").fetchone()[0])

    def test_multiple_images_wait_for_all_then_resume_without_duplicate_uploads(self):
        second = "urn:li:image:ExampleB"
        prepared = self.queue.prepare(batch(raw_post(images=(IMAGE, second))))
        self.assertEqual(
            prepared["image_batches"], [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA,urn%3Ali%3Aimage%3AExampleB)"}]
        )
        self.queue.supply_images(image_batch(IMAGE))
        self.assertEqual(self.counts(), {"pending": 1})
        self.queue.supply_images(image_batch(second))
        self.assertEqual(self.counts(), {"ready": 1})
        wp = FakeWordPress()
        wp.fail_once = True
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertIn("import: RuntimeError: simulated WordPress failure", log.getvalue())
        self.assertEqual(len(wp.media), 2)
        self.assertEqual(len(wp.posts), 0)
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET retry_at=0")
        self.assertEqual(self.queue.prepare({"results": {}})["image_batches"], [])
        process_one(self.queue, wp, self.root, downloader=fake_download)
        self.assertEqual(len(wp.media), 2)
        self.assertEqual(len(wp.posts), 1)
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)

    def test_expired_image_and_crash_recovery(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.supply_images(image_batch())
        self.assertIsNotNone(self.queue.claim())
        self.queue.recover()
        self.assertEqual(self.counts(), {"ready": 1})
        with self.queue.connect() as db:
            db.execute("UPDATE images SET expires=0")
        self.assertIsNone(self.queue.claim())
        self.assertEqual(
            self.queue.prepare({"results": {}})["image_batches"], [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}]
        )

    def test_invalid_image_expiry_is_rejected_not_raised(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        now = int(time.time())

        def response(expires):
            image = image_batch()["results"][IMAGE]
            image["downloadUrlExpiresAt"] = expires
            return {"results": {IMAGE: image}}

        for expires in (10**400, float("inf"), True, "tomorrow", (now + 10) * 1000, (now + 400 * 86400) * 1000):
            with self.subTest(expires=expires):
                result = self.queue.supply_images(response(expires))
                self.assertEqual(result["unavailable_images"], 1)
                self.assertEqual(
                    result["rejected"],
                    [{"id": IMAGE, "reason": "Image download URL is invalid or expired"}],
                )

    def test_long_lived_or_missing_image_expiry_is_accepted(self):
        now = int(time.time())
        for expires in ((now + 60 * 86400) * 1000, None):
            with self.subTest(expires=expires):
                queue = Queue(self.root / f"expiry-{expires}.sqlite3", ORG)
                queue.prepare(batch(raw_post(images=(IMAGE,))))
                image = image_batch()["results"][IMAGE]
                image["downloadUrlExpiresAt"] = expires
                result = queue.supply_images({"results": {IMAGE: image}})
                self.assertEqual(result["rejected"], [])
                self.assertEqual(result["supplied_references"], 1)

    def test_existing_wordpress_import_is_reused(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.posts[URN] = 52
        process_one(self.queue, wp, self.root)
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT wp_id FROM jobs").fetchone()[0], 52)

    def test_cached_attachment_deleted_in_wordpress_is_imported_again(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.supply_images(image_batch(IMAGE))
        wp = FakeWordPress()
        wp.fail_once = True
        with redirect_stdout(StringIO()):
            self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertEqual(len(wp.media), 1)
        del wp.media[URN, 1]
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET retry_at=0")
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertEqual(wp.posts, {})
        self.assertIn("confirm image 1: MissingAttachmentError", log.getvalue())
        self.assertEqual(self.counts(), {"pending": 1})
        with self.queue.connect() as db:
            row = db.execute("SELECT attachment_id, url FROM images").fetchone()
        self.assertEqual((row["attachment_id"], row["url"]), (None, None))
        self.assertEqual(
            self.queue.prepare({"results": {}})["image_batches"],
            [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}],
        )
        self.queue.supply_images(image_batch(IMAGE))
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET retry_at=0")
        self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertEqual(len(wp.media), 1)
        self.assertEqual(len(wp.posts), 1)
        self.assertEqual(self.counts(), {"imported": 1})

    def test_partial_post_results_and_untrusted_cdn(self):
        rejected = self.queue.prepare({"results": {}, "errors": {URN: {"status": 403}}})
        self.assertEqual(rejected["accepted"], 0)
        self.assertEqual(rejected["rejected"], [{"id": URN, "reason": "LinkedIn reported status 403"}])
        missing = self.queue.prepare({"requested_ids": [URN], "response": {"results": {}}})
        self.assertEqual(missing["rejected"], [{"id": URN, "reason": "LinkedIn did not return this post"}])
        self.assertEqual(self.queue.prepare({"requested_ids": [URN], "response": batch(raw_post())})["accepted"], 1)
        self.assertFalse(valid_download_url("https://media.licdn.com.evil.example/a.jpg"))
        self.assertFalse(valid_download_url("http://media.licdn.com/a.jpg"))
        self.assertFalse(valid_download_url("https://127.0.0.1/a.jpg"))
        self.assertTrue(valid_download_url("https://media.licdn-ei.com/a.jpg"))

    def test_partial_post_batch_queues_good_posts_and_reports_the_bad_ones(self):
        bad = BAD
        malformed = raw_post(BAD, content={"multiImage": "invalid"})
        prepared = self.queue.prepare(
            {
                "results": {URN: raw_post(), bad: malformed},
                "statuses": {URN: 200, bad: 404},
                "errors": {bad: {"status": 404, "message": "Not found"}},
            }
        )
        self.assertEqual(prepared["accepted"], 1)
        self.assertEqual(prepared["not_found"], [bad])
        self.assertEqual(prepared["rejected"], [{"id": bad, "reason": "LinkedIn reported status 404"}])
        self.assertEqual(self.counts(), {"ready": 1})

    def test_rejected_posts_are_recorded_and_counted(self):
        rejected = {"results": {}, "errors": {URN: {"status": 503, "message": "Temporarily unavailable"}}}
        self.queue.prepare(rejected)
        self.queue.prepare(rejected)
        self.assertEqual(
            self.queue.status()["rejected"],
            [{"urn": URN, "reason": "LinkedIn reported status 503", "seen": 2}],
        )

    def test_status_explains_pending_jobs_and_waiting_images(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.assertEqual(
            self.queue.status()["pending"],
            [
                {
                    "urn": URN,
                    "state": "pending",
                    "attempts": 0,
                    "error": None,
                    "retry_at": None,
                    "waiting_images": [IMAGE],
                }
            ],
        )

        self.queue.supply_images(image_batch())
        pending = self.queue.status()["pending"]
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["state"], "ready")
        self.assertEqual(pending[0]["waiting_images"], [])

    def test_status_pending_entry_reports_the_next_retry_time(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.fail_always = True
        before = int(time.time())
        with redirect_stdout(StringIO()):
            process_one(self.queue, wp, self.root)
        after = int(time.time())

        pending = self.queue.status()["pending"]
        self.assertEqual(len(pending), 1)
        entry = pending[0]
        # A text-only job needs no image, so the queue keeps it ready while it
        # waits for the retry time; retry_at still explains the wait.
        self.assertEqual((entry["state"], entry["attempts"]), ("ready", 1))
        self.assertEqual(entry["waiting_images"], [])
        self.assertIn("simulated WordPress failure", entry["error"])
        retry_at = datetime.fromisoformat(entry["retry_at"])
        self.assertEqual(retry_at.tzinfo, UTC)
        self.assertGreaterEqual(retry_at.timestamp(), before + 60)
        self.assertLessEqual(retry_at.timestamp(), after + 60)

    def test_deleted_posts_are_not_recorded(self):
        self.queue.prepare({"results": {}, "errors": {URN: {"status": 404, "message": "Not found"}}})
        self.assertEqual(self.queue.status()["rejected"], [])

    def test_report_counts_every_seen_post_and_groups_the_reasons(self):
        ready = "urn:li:share:1000000000000000003"
        blocked = "urn:li:share:1000000000000000004"
        reshare = "urn:li:share:1000000000000000005"
        deleted = "urn:li:share:1000000000000000006"
        blocked_image = "urn:li:image:ExampleBlocked"
        with patch.object(queue_module.time, "time", return_value=1700000000):
            self.queue.prepare(
                batch(
                    raw_post(),
                    raw_post(ready),
                    raw_post(blocked, images=(blocked_image,)),
                    raw_post(reshare, reshareContext={"parent": "urn:li:share:5"}),
                )
            )
        self.assertTrue(process_one(self.queue, FakeWordPress(), self.root, downloader=fake_download))
        unavailable = {"results": {blocked_image: {"id": blocked_image, "status": "NOT_FOUND"}}}
        for _ in range(3):
            self.queue.supply_images(unavailable)
        for _ in range(2):
            self.queue.prepare({"results": {}, "errors": {BAD: {"status": 503}}})
        self.queue.prepare({"results": {}, "errors": {deleted: {"status": 404}}})

        report = self.queue.report()
        seen_at = datetime.fromtimestamp(1700000000, UTC).isoformat()
        self.assertEqual(
            report,
            {
                "total": 5,
                "imported": 1,
                "failed": 0,
                "blocked": 1,
                "pending": 1,
                "processing": 0,
                "rejected": 1,
                "skipped": 1,
                "reasons": [
                    {"outcome": "rejected", "reason": "LinkedIn reported status 503", "count": 1},
                    {"outcome": "skipped", "reason": queue_module.SHORT_RESHARE_REASON, "count": 1},
                ],
                "skipped_reshares": [
                    {
                        "urn": reshare,
                        "reason": queue_module.SHORT_RESHARE_REASON,
                        "first_seen": seen_at,
                        "last_seen": seen_at,
                    }
                ],
            },
        )
        self.assertEqual(
            sum(
                report[name]
                for name in ("imported", "failed", "blocked", "pending", "processing", "rejected", "skipped")
            ),
            report["total"],
        )
        self.assertNotIn(deleted, json.dumps(report))

    def test_report_counts_an_imported_post_once_when_it_later_changes(self):
        self.queue.prepare(batch(raw_post()))
        self.assertTrue(process_one(self.queue, FakeWordPress(), self.root, downloader=fake_download))
        changed = batch(raw_post(author=OTHER_ORG))
        rejected = {"results": {}, "errors": {URN: {"status": 503}}}
        for response in (changed, rejected):
            with self.subTest(response=response):
                self.queue.prepare(response)
                report = self.queue.report()
                self.assertEqual((report["total"], report["imported"]), (1, 1))
                self.assertEqual((report["rejected"], report["skipped"], report["reasons"]), (0, 0, []))

    def test_an_accepted_post_clears_its_old_rejection(self):
        self.queue.prepare({"results": {}, "errors": {URN: {"status": 503}}})
        self.queue.prepare(batch(raw_post()))
        self.assertEqual(self.queue.status()["rejected"], [])

    def test_a_duplicate_accepted_post_clears_its_later_rejection(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.prepare({"results": {}, "errors": {URN: {"status": 503}}})
        prepared = self.queue.prepare(batch(raw_post()))
        self.assertEqual(prepared["accepted"], 0)
        self.assertEqual(prepared["duplicates"], 1)
        self.assertEqual(self.queue.status()["rejected"], [])

    def test_malformed_result_key_is_rejected_without_blocking_the_batch(self):
        bad = BAD
        wrong_id = raw_post()
        wrong_id["id"] = "urn:li:share:1000000000000000003"
        prepared = self.queue.prepare({"results": {URN: raw_post(), bad: wrong_id}})
        self.assertEqual(prepared["accepted"], 1)
        self.assertEqual(prepared["rejected"], [{"id": bad, "reason": "LinkedIn result key does not match post ID"}])

    def test_null_multi_image_post_does_not_block_the_batch(self):
        bad = BAD
        prepared = self.queue.prepare({"results": {URN: raw_post(), bad: raw_post(bad, content={"multiImage": None})}})
        self.assertEqual(prepared["accepted"], 2)
        self.assertEqual(prepared["skipped"], 0)
        self.assertEqual(prepared["rejected"], [])
        self.assertEqual(self.counts(), {"ready": 2})

    def test_reshares_need_200_characters_of_their_own_text(self):
        cases = (
            ("urn:li:share:1000000000000000011", "a" * 199, 0, 1),
            ("urn:li:share:1000000000000000012", "a" * 200, 1, 0),
            ("urn:li:share:1000000000000000013", "", 0, 1),
            ("urn:li:share:1000000000000000014", "   \n\n  ", 0, 1),
        )
        for urn, commentary, accepted, skipped in cases:
            with self.subTest(urn=urn):
                queue = Queue(self.root / f"length-{urn.rsplit(':', 1)[1]}.sqlite3", ORG)
                prepared = queue.prepare(batch(reshare(urn, commentary)))
                self.assertEqual(
                    (prepared["accepted"], prepared["duplicates"], prepared["skipped"]),
                    (accepted, 0, skipped),
                )
                if skipped:
                    with queue.connect() as db:
                        row = db.execute("SELECT outcome, reason FROM seen_posts WHERE urn=?", (urn,)).fetchone()
                    self.assertEqual((row["outcome"], row["reason"]), ("skipped", queue_module.SHORT_RESHARE_REASON))
                    self.assertEqual(queue.status()["counts"], {})
                else:
                    self.assertEqual(queue.status()["counts"], {"ready": 1})

    def test_reshare_length_resolves_markup_and_drops_trailing_person_tags(self):
        markup = " @[Alice](urn:li:person:1234567890)"
        trailing = "\n\n@[Alice](urn:li:person:1234567890) @[Bob](urn:li:person:0987654321)"
        short_markup = "urn:li:share:1000000000000000015"
        long_markup = "urn:li:share:1000000000000000016"
        short_people = "urn:li:share:1000000000000000017"
        long_people = "urn:li:share:1000000000000000018"
        with patch.dict(os.environ, {"OMIT_TRAILING_PERSON_TAGS": "false"}):
            prepared = self.queue.prepare(
                batch(
                    reshare(short_markup, "a" * 193 + markup),
                    reshare(long_markup, "a" * 194 + markup),
                    reshare(short_people, "a" * 199 + trailing),
                    reshare(long_people, "a" * 200 + trailing),
                )
            )
        self.assertEqual((prepared["accepted"], prepared["skipped"]), (2, 2))
        with self.queue.connect() as db:
            seen = {row["urn"]: row["reason"] for row in db.execute("SELECT urn, reason FROM seen_posts")}
            jobs = {row["urn"] for row in db.execute("SELECT urn FROM jobs")}
        self.assertEqual(
            seen,
            {short_markup: queue_module.SHORT_RESHARE_REASON, short_people: queue_module.SHORT_RESHARE_REASON},
        )
        self.assertEqual(jobs, {long_markup, long_people})

    def test_a_requested_short_reshare_is_imported_and_cleared_from_seen_posts(self):
        short = reshare(commentary="Short reshare")
        self.assertEqual(self.queue.prepare(batch(short))["skipped"], 1)
        self.queue.request(URN)
        prepared = self.queue.prepare({"requested_ids": [URN], "response": batch(short)})
        self.assertEqual((prepared["accepted"], prepared["duplicates"], prepared["skipped"]), (1, 0, 0))
        self.assertEqual(self.queue.status()["requests"], [])
        wp = FakeWordPress()
        self.assertTrue(process_one(self.queue, wp, self.root))
        self.assertIn(URN, wp.posts)
        self.assertEqual(self.counts(), {"imported": 1})
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM seen_posts").fetchone()[0], 0)

    def test_a_short_reshare_seen_again_after_its_import_is_a_duplicate(self):
        short = reshare(commentary="Short reshare")
        self.queue.request(URN)
        self.queue.prepare({"requested_ids": [URN], "response": batch(short)})
        wp = FakeWordPress()
        self.assertTrue(process_one(self.queue, wp, self.root))
        prepared = self.queue.prepare(batch(short))
        self.assertEqual((prepared["accepted"], prepared["duplicates"], prepared["skipped"]), (0, 1, 0))
        self.assertFalse(process_one(self.queue, wp, self.root))
        self.assertEqual(len(wp.posts), 1)
        self.assertEqual(self.counts(), {"imported": 1})
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM seen_posts").fetchone()[0], 0)

    def test_a_long_reshare_seen_again_after_its_import_creates_nothing(self):
        long = reshare(commentary="a" * 200)
        self.queue.prepare(batch(long))
        wp = FakeWordPress()
        self.assertTrue(process_one(self.queue, wp, self.root))
        wp.posts.clear()
        prepared = self.queue.prepare(batch(long))
        self.assertEqual((prepared["accepted"], prepared["duplicates"], prepared["skipped"]), (0, 1, 0))
        self.assertFalse(process_one(self.queue, wp, self.root))
        self.assertEqual(wp.posts, {})
        self.assertEqual(self.counts(), {"imported": 1})
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM seen_posts").fetchone()[0], 0)

    def test_reshares_from_another_author_or_not_public_are_still_skipped(self):
        other = raw_post(
            "urn:li:share:1000000000000000021",
            commentary="a" * 200,
            author=OTHER_ORG,
            reshareContext={"parent": "urn:li:share:5"},
        )
        private = raw_post(
            "urn:li:share:1000000000000000022",
            commentary="a" * 200,
            visibility="PRIVATE",
            reshareContext={"parent": "urn:li:share:5"},
        )
        prepared = self.queue.prepare(batch(other, private))
        self.assertEqual((prepared["accepted"], prepared["skipped"]), (0, 2))
        with self.queue.connect() as db:
            reasons = {row["urn"]: row["reason"] for row in db.execute("SELECT urn, reason FROM seen_posts")}
        self.assertEqual(reasons[other["id"]], "post author is no longer the configured organization")
        self.assertEqual(reasons[private["id"]], "post is no longer public and published")

    def test_malformed_image_result_is_rejected_without_losing_valid_updates(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        good = image_batch(IMAGE)["results"][IMAGE]
        result = self.queue.supply_images(
            {"results": {IMAGE: good, "urn:li:image:Bad": {"id": "urn:li:image:Other", "status": "AVAILABLE"}}}
        )
        self.assertEqual(result["supplied_references"], 1)
        self.assertEqual(result["rejected"], [{"id": "urn:li:image:Bad", "reason": "Image result is invalid"}])
        self.assertEqual(self.counts(), {"ready": 1})
        with self.queue.connect() as db:
            self.assertIsNotNone(db.execute("SELECT url FROM images WHERE urn=?", (IMAGE,)).fetchone()[0])

    def test_unexpected_error_is_recorded_instead_of_stopping_the_worker(self):
        # The temporary download folder can't be created (here: its parent is
        # missing; in production: a full disk or a permission error). The job
        # must be recorded as failed and retried, not left in 'processing'.
        self.queue.prepare(batch(raw_post()))
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, FakeWordPress(), self.root / "missing"))
        with self.queue.connect() as db:
            job = db.execute("SELECT state, attempts, error FROM jobs").fetchone()
        self.assertIn(job["state"], ("pending", "ready"))
        self.assertEqual(job["attempts"], 1)
        self.assertTrue(job["error"].startswith("import: FileNotFoundError"), job["error"])
        self.assertIn("failed: import: FileNotFoundError", log.getvalue())

    def test_failures_back_off_then_stop_in_failed_state(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.fail_always = True
        expected_delays = [60, 120, 240, 480]
        delays = []
        for _ in range(5):
            before = int(time.time())
            with redirect_stdout(StringIO()):
                self.assertTrue(process_one(self.queue, wp, self.root))
            after = int(time.time())
            with self.queue.connect() as db:
                job = db.execute("SELECT state, attempts, error, retry_at FROM jobs").fetchone()
                self.assertEqual(job["attempts"], len(delays) + 1)
                self.assertIn("import: RuntimeError: simulated WordPress failure", job["error"])
                if job["attempts"] < 5:
                    self.assertIn(job["state"], ("pending", "ready"))
                    expected = expected_delays[len(delays)]
                    self.assertGreaterEqual(job["retry_at"], before + expected)
                    self.assertLessEqual(job["retry_at"], after + expected)
                    delays.append(job["retry_at"] - before)
                    db.execute("UPDATE jobs SET retry_at=0")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(job["retry_at"], 0)
        self.assertEqual(len(delays), 4)
        status = self.queue.status()
        self.assertEqual(status["counts"], {"failed": 1})
        self.assertEqual(
            status["failed"],
            [
                {
                    "urn": URN,
                    "attempts": 5,
                    "error": "import: RuntimeError: simulated WordPress failure",
                }
            ],
        )

    def test_retry_puts_a_failed_job_back_in_the_queue(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.fail_always = True
        for _ in range(5):
            with redirect_stdout(StringIO()):
                process_one(self.queue, wp, self.root)
            with self.queue.connect() as db:
                db.execute("UPDATE jobs SET retry_at=0")
        self.assertEqual(self.counts(), {"failed": 1})
        self.assertEqual(self.queue.retry(URN), 1)
        with self.queue.connect() as db:
            job = db.execute("SELECT state, attempts, error, retry_at FROM jobs").fetchone()
            self.assertEqual((job["state"], job["attempts"], job["error"], job["retry_at"]), ("ready", 0, None, 0))
        self.assertEqual(self.queue.retry(all=True), 0)
        with self.assertRaises(ValueError):
            self.queue.retry("urn:li:share:999")
        wp.fail_always = False
        self.assertTrue(process_one(self.queue, wp, self.root))
        self.assertEqual(self.counts(), {"imported": 1})

    def test_retry_command_resets_a_failed_job(self):
        state = self.root / "state"
        state.mkdir()
        queue = Queue(state / "queue.sqlite3", ORG)
        queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.fail_always = True
        for _ in range(5):
            with redirect_stdout(StringIO()):
                process_one(queue, wp, self.root)
            with queue.connect() as db:
                db.execute("UPDATE jobs SET retry_at=0")
        with (
            patch.dict(
                os.environ,
                {"MIRROR_STATE_DIR": str(state), "LINKEDIN_ORGANIZATION_URN": ORG},
                clear=False,
            ),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "retry", URN]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        self.assertIn("Retried 1 job(s)", out.getvalue())
        self.assertEqual(queue.status()["counts"], {"ready": 1})

    def test_report_command_prints_a_summary_or_json(self):
        state = self.root / "state"
        state.mkdir()
        queue = Queue(state / "queue.sqlite3", ORG)
        reshare = "urn:li:share:1000000000000000005"
        queue.prepare(batch(raw_post()))
        queue.prepare(batch(raw_post(reshare, reshareContext={"parent": "urn:li:share:5"})))
        queue.prepare({"results": {}, "errors": {BAD: {"status": 503}}})
        environment = {"MIRROR_STATE_DIR": str(state), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "report"]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        text = out.getvalue()
        self.assertIn("Seen posts: 3", text)
        self.assertRegex(text, r"pending\s+1")
        self.assertRegex(text, r"rejected\s+1")
        self.assertRegex(text, r"skipped\s+1")
        self.assertIn("Rejected reasons:", text)
        self.assertIn("LinkedIn reported status 503", text)
        self.assertIn("Skipped reasons:", text)
        self.assertIn(queue_module.SHORT_RESHARE_REASON, text)
        self.assertIn("Skipped reshares:", text)
        self.assertIn(reshare, text)
        self.assertIn(f"https://www.linkedin.com/feed/update/{reshare}/", text)
        self.assertIn("sudo linkedin-wordpress-mirror fetch <urn>", text)

        with (
            patch.dict(os.environ, environment, clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "report", "--json"]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        self.assertEqual(json.loads(out.getvalue()), queue.report())

    def test_report_lists_skipped_reshares_newest_first_with_both_dates(self):
        first = "urn:li:share:1000000000000000031"
        second = "urn:li:share:1000000000000000032"
        legacy = "urn:li:share:1000000000000000033"
        with_job = "urn:li:share:1000000000000000034"
        with patch.object(queue_module.time, "time", return_value=1000):
            self.queue.prepare(batch(reshare(first, "A short reshare.")))
        with patch.object(queue_module.time, "time", return_value=2000):
            self.queue.prepare(batch(reshare(second, "Another short reshare.")))
        with patch.object(queue_module.time, "time", return_value=3000):
            self.queue.prepare(batch(reshare(first, "A short reshare.")))
        with self.queue.connect() as db:
            db.execute(
                "INSERT INTO jobs (urn,payload,published_ms,state) VALUES (?,?,?,?)",
                (with_job, None, 1669550430000, "imported"),
            )
            db.execute(
                "INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen) VALUES (?,?,?,?,?,?)",
                (with_job, "skipped", queue_module.SHORT_RESHARE_REASON, 4000, 4000, 1),
            )
            db.execute(
                "INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen) VALUES (?,?,?,?,?,?)",
                (legacy, "skipped", "post became a reshare", 500, 1500, 1),
            )

        report = self.queue.report()

        def seen_at(seconds):
            return datetime.fromtimestamp(seconds, UTC).isoformat()

        self.assertEqual(
            report["skipped_reshares"],
            [
                {
                    "urn": first,
                    "reason": queue_module.SHORT_RESHARE_REASON,
                    "first_seen": seen_at(1000),
                    "last_seen": seen_at(3000),
                },
                {
                    "urn": second,
                    "reason": queue_module.SHORT_RESHARE_REASON,
                    "first_seen": seen_at(2000),
                    "last_seen": seen_at(2000),
                },
                {
                    "urn": legacy,
                    "reason": "post became a reshare",
                    "first_seen": seen_at(500),
                    "last_seen": seen_at(1500),
                },
            ],
        )
        self.assertEqual((report["total"], report["imported"], report["skipped"]), (4, 1, 3))

    def test_report_command_lists_skipped_reshares_newest_first_in_text(self):
        state = self.root / "report-reshares-text"
        state.mkdir()
        queue = Queue(state / "queue.sqlite3", ORG)
        older = "urn:li:share:1000000000000000041"
        newer = "urn:li:share:1000000000000000042"
        with queue.connect() as db:
            db.execute(
                "INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen) VALUES (?,?,?,?,?,?)",
                (older, "skipped", "post became a reshare", 1699900000, 1700000000, 1),
            )
            db.execute(
                "INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen) VALUES (?,?,?,?,?,?)",
                (newer, "skipped", queue_module.SHORT_RESHARE_REASON, 1700000000, 1700150000, 1),
            )
        environment = {"MIRROR_STATE_DIR": str(state), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "report"]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        lines = out.getvalue().splitlines()
        start = lines.index("Skipped reshares:")
        self.assertEqual(len(lines[start:]), 4)
        for line, urn, last_seen in (
            (lines[start + 1], newer, "2023-11-16"),
            (lines[start + 2], older, "2023-11-14"),
        ):
            self.assertTrue(line.startswith(f"  {last_seen}  "), line)
            self.assertIn(urn, line)
            self.assertIn(f"https://www.linkedin.com/feed/update/{urn}/", line)
        self.assertIn("sudo linkedin-wordpress-mirror fetch <urn>", lines[start + 3])

    def test_report_omits_the_skipped_reshares_section_when_there_are_none(self):
        state = self.root / "report-no-reshares"
        state.mkdir()
        queue = Queue(state / "queue.sqlite3", ORG)
        queue.prepare(batch(raw_post()))
        environment = {"MIRROR_STATE_DIR": str(state), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "report"]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        self.assertNotIn("Skipped reshares:", out.getvalue())
        with (
            patch.dict(os.environ, environment, clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "report", "--json"]),
            redirect_stdout(StringIO()) as out,
        ):
            main()
        self.assertEqual(json.loads(out.getvalue())["skipped_reshares"], [])

    def test_ineligible_or_missing_payload_fails_once_without_retrying(self):
        self.queue.prepare(batch(raw_post()))
        with self.queue.connect() as db:
            payload = json.loads(db.execute("SELECT payload FROM jobs").fetchone()[0])
            payload["author"] = OTHER_ORG
            db.execute("UPDATE jobs SET payload=?", (json.dumps(payload),))
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, FakeWordPress(), self.root))
        self.assertIn("post author is no longer the configured organization", log.getvalue())
        with self.queue.connect() as db:
            job = db.execute("SELECT state, attempts, error, retry_at FROM jobs").fetchone()
            self.assertEqual((job["state"], job["attempts"], job["retry_at"]), ("failed", 1, 0))
            self.assertEqual(job["error"], "parse stored post: post author is no longer the configured organization")

        self.queue.retry(URN)
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET payload=NULL")
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, FakeWordPress(), self.root))
        self.assertIn("stored LinkedIn post payload is empty", log.getvalue())
        with self.queue.connect() as db:
            job = db.execute("SELECT state, attempts, error FROM jobs").fetchone()
            self.assertEqual((job["state"], job["attempts"]), ("failed", 1))
            self.assertEqual(job["error"], "parse stored post: stored LinkedIn post payload is empty")

    def test_opens_and_migrates_the_current_production_schema(self):
        legacy = """
        CREATE TABLE jobs (
            urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported')),
            wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE images (
            post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
            position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
            attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
            PRIMARY KEY (post_urn, position)
        );
        CREATE INDEX images_urn ON images(urn);
        """
        path = self.root / "legacy.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(legacy)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at) VALUES (?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "pending", None, 0),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url,expires) VALUES (?,?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg?signature=x", int(time.time()) + 600),
        )
        db.commit()
        db.close()

        queue = Queue(path, ORG)
        with queue.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            job = db.execute("SELECT state, attempts, error FROM jobs").fetchone()
            self.assertEqual((job["state"], job["attempts"], job["error"]), ("pending", 0, None))
            image = db.execute("SELECT urn, position FROM images").fetchone()
            self.assertEqual((image["urn"], image["position"]), (IMAGE, 1))
        self.assertEqual(queue.status()["counts"], {"pending": 1})
        self.assertEqual(queue.prepare({"results": {}})["image_batches"], [])
        self.assertEqual(queue.status()["counts"], {"ready": 1})

    def test_opens_a_version_3_queue_and_adds_seen_posts(self):
        path = self.root / "version3.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(VERSION_3_SCHEMA)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "failed", "import: RuntimeError", 0, 4),
        )
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at) VALUES (?,?,?,?,?,?)",
            (BAD, None, 1669550431000, "blocked", "block image: urn:li:image:Other is unavailable", 0),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url,unavailable_attempts) VALUES (?,?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg?signature=x", 2),
        )
        db.commit()
        db.close()

        queue = Queue(path, ORG)
        with queue.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, state, attempts FROM jobs ORDER BY urn")],
                [(URN, "failed", 4), (BAD, "blocked", 0)],
            )
            image = db.execute("SELECT urn, unavailable_attempts FROM images").fetchone()
            self.assertEqual((image["urn"], image["unavailable_attempts"]), (IMAGE, 2))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM seen_posts").fetchone()[0], 0)
        self.assertEqual(queue.status()["counts"], {"failed": 1, "blocked": 1})
        self.assertEqual(queue.status()["rejected"], [])
        queue.prepare({"results": {}, "errors": {URN: {"status": 503}}})
        self.assertEqual(
            queue.status()["rejected"], [{"urn": URN, "reason": "LinkedIn reported status 503", "seen": 1}]
        )

    def test_image_unavailable_three_times_blocks_its_job(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        unavailable = {"results": {IMAGE: {"id": IMAGE, "status": "NOT_FOUND"}}}
        for _ in range(2):
            result = self.queue.supply_images(unavailable)
            self.assertEqual(result["unavailable_images"], 1)
            self.assertEqual(self.counts(), {"pending": 1})
            self.assertEqual(
                self.queue.prepare({"results": {}})["image_batches"],
                [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}],
            )
        self.queue.supply_images(unavailable)
        status = self.queue.status()
        self.assertEqual(status["counts"], {"blocked": 1})
        self.assertEqual(status["pending"], [])
        self.assertEqual(
            status["blocked"],
            [
                {
                    "urn": URN,
                    "attempts": 0,
                    "error": f"block image: {IMAGE} is unavailable (LinkedIn status NOT_FOUND)",
                }
            ],
        )
        self.assertEqual(self.queue.prepare({"results": {}})["image_batches"], [])
        self.assertIsNone(self.queue.claim())

    def test_image_error_map_counts_towards_the_three_strike_block(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        error = {"results": {}, "errors": {IMAGE: {"status": 404, "message": "Not found"}}}
        for _ in range(3):
            result = self.queue.supply_images(error)
            self.assertEqual(result["unavailable_images"], 1)
        self.assertEqual(self.counts(), {"blocked": 1})
        self.assertEqual(self.queue.prepare({"results": {}})["image_batches"], [])
        self.assertIsNone(self.queue.claim())

    def test_transient_image_status_retries_without_a_strike(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        unavailable = {"results": {IMAGE: {"id": IMAGE, "status": 503}}}
        now = int(time.time())
        for _ in range(3):
            result = self.queue.supply_images(unavailable)
            self.assertEqual(result["unavailable_images"], 1)
            self.assertEqual(self.counts(), {"pending": 1})
        with self.queue.connect() as db:
            attempts = db.execute("SELECT unavailable_attempts FROM images").fetchone()[0]
            job = db.execute("SELECT state, attempts, error, retry_at FROM jobs").fetchone()
        self.assertEqual(attempts, 0)
        self.assertEqual(job["state"], "pending")
        self.assertEqual(job["attempts"], 0)
        self.assertIn("temporarily unavailable", job["error"])
        self.assertGreaterEqual(job["retry_at"], now + 60 - 1)
        self.queue.supply_images(image_batch(IMAGE))
        self.assertEqual(self.counts(), {"ready": 1})
        with self.queue.connect() as db:
            job = db.execute("SELECT error, retry_at FROM jobs").fetchone()
        self.assertIsNone(job["error"])
        self.assertEqual(job["retry_at"], 0)
        self.assertIsNotNone(self.queue.claim())

    def test_image_responses_leave_a_failed_import_waiting_for_its_retry(self):
        later = int(time.time()) + 3600
        failure = "create draft: WordPress is down"
        for images in ((), (IMAGE,)):
            with self.subTest(images=images):
                queue = Queue(self.root / f"failed-{len(images)}.sqlite3", ORG)
                queue.prepare(batch(raw_post(images=images)))
                with queue.connect() as db:
                    db.execute("UPDATE jobs SET attempts=2, error=?, retry_at=?", (failure, later))
                queue.supply_images({"results": {IMAGE: {"id": IMAGE, "status": 503}}})
                queue.supply_images(image_batch(IMAGE))
                with queue.connect() as db:
                    job = dict(db.execute("SELECT state, attempts, error, retry_at FROM jobs").fetchone())
                self.assertEqual(job, {"state": "ready", "attempts": 2, "error": failure, "retry_at": later})

    def test_transient_image_error_map_statuses_do_not_block(self):
        for status in (429, 503, None):
            with self.subTest(status=status):
                queue = Queue(self.root / f"transient-{status}.sqlite3", ORG)
                queue.prepare(batch(raw_post(images=(IMAGE,))))
                error = {"results": {}, "errors": {IMAGE: {"message": "Temporarily unavailable"}}}
                if status is not None:
                    error["errors"][IMAGE]["status"] = status
                for _ in range(3):
                    result = queue.supply_images(error)
                    self.assertEqual(result["unavailable_images"], 1)
                self.assertEqual(queue.status()["counts"], {"pending": 1})
                with queue.connect() as db:
                    attempts = db.execute("SELECT unavailable_attempts FROM images").fetchone()[0]
                self.assertEqual(attempts, 0)

    def test_missing_image_status_is_transient(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        unavailable = {"results": {IMAGE: {"id": IMAGE}}}
        for _ in range(3):
            result = self.queue.supply_images(unavailable)
            self.assertEqual(result["unavailable_images"], 1)
        self.assertEqual(self.counts(), {"pending": 1})
        with self.queue.connect() as db:
            attempts = db.execute("SELECT unavailable_attempts FROM images").fetchone()[0]
        self.assertEqual(attempts, 0)

    def test_permanent_image_statuses_still_block_after_three(self):
        for status in (403, 404, 410):
            with self.subTest(status=status):
                queue = Queue(self.root / f"permanent-{status}.sqlite3", ORG)
                queue.prepare(batch(raw_post(images=(IMAGE,))))
                unavailable = {"results": {IMAGE: {"id": IMAGE, "status": status}}}
                for _ in range(3):
                    queue.supply_images(unavailable)
                self.assertEqual(queue.status()["counts"], {"blocked": 1})
                with queue.connect() as db:
                    attempts = db.execute("SELECT unavailable_attempts FROM images").fetchone()[0]
                self.assertEqual(attempts, 3)

    def test_invalid_image_error_key_is_rejected_but_not_counted(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        error = {"results": {}, "errors": {"urn:li:image:Bad": {"status": 404}}}
        for _ in range(3):
            result = self.queue.supply_images(error)
            self.assertEqual(result["unavailable_images"], 1)
        self.assertEqual(self.counts(), {"pending": 1})
        self.assertEqual(
            self.queue.prepare({"results": {}})["image_batches"],
            [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}],
        )

    def test_retry_unblocks_an_image_and_resets_its_counter(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        unavailable = {"results": {IMAGE: {"id": IMAGE, "status": "NOT_FOUND"}}}
        for _ in range(3):
            self.queue.supply_images(unavailable)
        self.assertEqual(self.counts(), {"blocked": 1})
        self.assertEqual(self.queue.retry(URN), 1)
        self.assertEqual(self.counts(), {"pending": 1})
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT unavailable_attempts FROM images").fetchone()[0], 0)
        self.queue.supply_images(unavailable)
        self.assertEqual(self.counts(), {"pending": 1})
        self.queue.supply_images(image_batch(IMAGE))
        self.assertEqual(self.counts(), {"ready": 1})

    def test_upgrades_a_version_2_queue_without_losing_attempts(self):
        version_2 = """
        CREATE TABLE jobs (
            urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported','failed')),
            wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE images (
            post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
            position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
            attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
            PRIMARY KEY (post_urn, position)
        );
        CREATE INDEX images_urn ON images(urn);
        PRAGMA user_version=2;
        """
        path = self.root / "version2.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(version_2)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "failed", "create draft: RuntimeError", 0, 4),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url) VALUES (?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg?signature=x"),
        )
        db.commit()
        db.close()

        queue = Queue(path, ORG)
        with queue.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            job = db.execute("SELECT state, attempts, error FROM jobs").fetchone()
            self.assertEqual((job["state"], job["attempts"]), ("failed", 4))
            self.assertEqual(db.execute("SELECT unavailable_attempts FROM images").fetchone()[0], 0)
        self.assertEqual(queue.status()["failed"][0]["attempts"], 4)
        self.assertEqual(queue.retry(URN), 1)
        self.assertEqual(queue.status()["counts"], {"ready": 1})

    def test_a_version_5_queue_opens_without_schema_changes(self):
        path = self.root / "version5.sqlite3"
        queue = Queue(path, ORG)
        queue.prepare(batch(raw_post(images=(IMAGE,))))
        queue.prepare({"results": {}, "errors": {BAD: {"status": 503}}})
        with queue.connect() as db:
            before = [tuple(row) for row in db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")]

        reopened = Queue(path, ORG)

        with reopened.connect() as db:
            after = [tuple(row) for row in db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")]
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(before, after)
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, state FROM jobs")],
                [(URN, "pending")],
            )
            self.assertEqual([tuple(row) for row in db.execute("SELECT urn, position FROM images")], [(IMAGE, 1)])
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, outcome FROM seen_posts")],
                [(BAD, "rejected")],
            )

    def test_a_version_4_queue_upgrades_to_requests_and_keeps_every_row(self):
        path = self.root / "version4.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(VERSION_4_SCHEMA)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "failed", "import: RuntimeError", 0, 4),
        )
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (BAD, None, 1669550431000, "blocked", "block image: urn:li:image:Other is unavailable", 0, 0),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url,unavailable_attempts) VALUES (?,?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg?signature=x", 2),
        )
        db.execute(
            "INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen) VALUES (?,?,?,?,?,?)",
            ("urn:li:share:1000000000000000005", "skipped", "post became a reshare", 10, 20, 3),
        )
        before_schema = {
            (row[0], row[1], row[2])
            for row in db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
        }
        db.commit()
        db.close()

        queue = Queue(path, ORG)

        with queue.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, state, attempts FROM jobs ORDER BY urn")],
                [(URN, "failed", 4), (BAD, "blocked", 0)],
            )
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, unavailable_attempts FROM images")],
                [(IMAGE, 2)],
            )
            self.assertEqual(
                [tuple(row) for row in db.execute("SELECT urn, outcome, seen FROM seen_posts")],
                [("urn:li:share:1000000000000000005", "skipped", 3)],
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 0)
            after_schema = {
                (row[0], row[1], row[2])
                for row in db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name")
            }
            self.assertTrue(before_schema.issubset(after_schema))
            self.assertEqual(
                {name for _type, name, _sql in after_schema - before_schema},
                {"requests", "sqlite_autoindex_requests_1"},
            )
        self.assertEqual(queue.status()["counts"], {"failed": 1, "blocked": 1})

    def test_a_failing_migration_leaves_the_previous_version_and_rows(self):
        path = self.root / "version3-failing.sqlite3"
        db = sqlite3.connect(path)
        db.executescript(VERSION_3_SCHEMA)
        db.execute(
            "INSERT INTO jobs (urn,payload,published_ms,state,error,retry_at,attempts) VALUES (?,?,?,?,?,?,?)",
            (URN, json.dumps(raw_post(images=(IMAGE,))), 1669550430000, "failed", "import: RuntimeError", 0, 4),
        )
        db.execute(
            "INSERT INTO images (post_urn,position,urn,url) VALUES (?,?,?,?)",
            (URN, 1, IMAGE, "https://media.licdn.com/example.jpg"),
        )
        db.commit()
        db.close()

        migrations = list(queue_module.MIGRATIONS)
        migrations[-1] = (5, lambda _db: (_ for _ in ()).throw(RuntimeError("migration failed")))
        with (
            patch.object(queue_module, "MIGRATIONS", migrations),
            self.assertRaisesRegex(RuntimeError, "migration failed"),
        ):
            Queue(path, ORG)

        db = sqlite3.connect(path)
        try:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 1)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='seen_posts'").fetchone()[0],
                0,
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='requests'").fetchone()[0],
                0,
            )
        finally:
            db.close()

    def test_authenticated_bridge(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        self.assertEqual(bridge_call(app, "wrong", "POST", "/prepare", batch(raw_post()))[0], "401 Unauthorized")
        self.assertEqual(self.counts(), {})
        self.assertEqual(bridge_call(app, token, "POST", "/prepare", batch(raw_post()))[1]["accepted"], 1)

    def test_bridge_endpoints_and_errors(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        self.assertEqual(
            bridge_call(app, token, "GET", "/status"),
            ("200 OK", {"counts": {}, "pending": [], "failed": [], "blocked": [], "rejected": [], "requests": []}),
        )
        self.queue.prepare(batch(raw_post()))
        self.assertEqual(
            bridge_call(app, token, "GET", "/status"),
            (
                "200 OK",
                {
                    "counts": {"ready": 1},
                    "pending": [
                        {
                            "urn": URN,
                            "state": "ready",
                            "attempts": 0,
                            "error": None,
                            "retry_at": None,
                            "waiting_images": [],
                        }
                    ],
                    "failed": [],
                    "blocked": [],
                    "rejected": [],
                    "requests": [],
                },
            ),
        )
        self.assertEqual(bridge_call(app, token, "GET", "/missing")[0], "404 Not Found")
        self.assertEqual(
            bridge_call(app, token, "POST", "/prepare", batch(raw_post()), content_type="text/plain")[0],
            "415 Unsupported Media Type",
        )
        self.assertEqual(
            bridge_call(app, token, "POST", "/prepare", batch(raw_post()), content_length=5 * 1024 * 1024)[0],
            "413 Payload Too Large",
        )
        self.assertEqual(
            bridge_call(app, token, "POST", "/prepare", b'{"results":'),
            ("400 Bad Request", {"error": "Invalid JSON payload"}),
        )
        self.assertEqual(
            bridge_call(app, token, "POST", "/prepare", {"unexpected": True}),
            ("400 Bad Request", {"error": "Expected a LinkedIn batch posts response with results"}),
        )
        self.assertEqual(
            bridge_call(app, token, "POST", "/images", []),
            ("400 Bad Request", {"error": "Expected a LinkedIn batch images response with results"}),
        )

    def test_bridge_does_not_leak_an_unexpected_value_error(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        with patch.object(self.queue, "prepare", side_effect=ValueError("failed at /secret/path")):
            with self.assertLogs("linkedin_mirror.__main__", level="ERROR") as logs:
                status, payload = bridge_call(app, token, "POST", "/prepare", batch(raw_post()))
        self.assertEqual(status, "500 Internal Server Error")
        self.assertEqual(payload, {"error": "Internal server error"})
        self.assertIn("failed at /secret/path", "\n".join(logs.output))

    def test_bridge_returns_503_when_the_queue_is_locked(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        with patch.object(self.queue, "prepare", side_effect=sqlite3.OperationalError("database is locked")):
            status, payload = bridge_call(app, token, "POST", "/prepare", batch(raw_post()))
        self.assertEqual(status, "503 Service Unavailable")
        self.assertIn("try again", payload["error"].lower())

    def test_bridge_returns_500_for_an_unexpected_error(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        with patch.object(self.queue, "prepare", side_effect=RuntimeError("simulated failure")):
            status, payload = bridge_call(app, token, "POST", "/prepare", batch(raw_post()))
        self.assertEqual(status, "500 Internal Server Error")
        self.assertEqual(payload, {"error": "Internal server error"})

    def test_queue_status_and_finish(self):
        self.assertEqual(self.counts(), {})
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.assertEqual(self.counts(), {"pending": 1})
        self.queue.finish(URN, 77)
        self.assertEqual(self.counts(), {"imported": 1})
        with self.queue.connect() as db:
            job = db.execute("SELECT wp_id, payload FROM jobs").fetchone()
            self.assertEqual(job["wp_id"], 77)
            self.assertIsNone(job["payload"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)

    def test_worker_records_a_failure(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.fail_once = True
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, wp, self.root))
        self.assertIn(f"Import of {URN} failed: import: RuntimeError: simulated WordPress failure", log.getvalue())
        self.assertEqual(self.counts(), {"ready": 1})
        with self.queue.connect() as db:
            job = db.execute("SELECT error, retry_at, attempts FROM jobs").fetchone()
            self.assertEqual(job["error"], "import: RuntimeError: simulated WordPress failure")
            self.assertEqual(job["attempts"], 1)
            self.assertGreater(job["retry_at"], int(time.time()) + 30)

    def test_worker_records_an_image_mismatch(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.supply_images(image_batch())
        wp = FakeWordPress()
        wp.find_image = lambda post, image, position: Attachment("urn:li:image:Wrong", 9, "https://example.test/9.jpg")
        with redirect_stdout(StringIO()):
            self.assertTrue(process_one(self.queue, wp, self.root))
        with self.queue.connect() as db:
            self.assertEqual(
                db.execute("SELECT error FROM jobs").fetchone()[0],
                "import: ValueError: Imported images are incomplete or out of order",
            )
        self.assertEqual(wp.posts, {})
