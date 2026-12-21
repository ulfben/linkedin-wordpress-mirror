import json
import time
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from linkedin_mirror.__main__ import build_app
from linkedin_mirror.media import valid_download_url
from linkedin_mirror.queue import Queue
from linkedin_mirror.transform import Attachment
from linkedin_mirror.worker import process_one
from tests.test_transform import IMAGE, ORG, URN, raw_post

BAD = "urn:li:share:1000000000000000002"


def batch(*posts):
    return {"results": {post["id"]: post for post in posts}}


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

    def find_post(self, post):
        return self.posts.get(post.urn)

    def find_image(self, post, image, position):
        return self.media.get((post.urn, position))

    def import_image(self, post, image, position, path, extension):
        attachment = Attachment(image.urn, 100 + len(self.media), f"https://example.test/{position}.{extension}")
        self.media[post.urn, position] = attachment
        return attachment

    def create_draft(self, post, title, content, featured):
        if self.fail_once:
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

    def test_text_only_draft_and_dedup(self):
        self.assertEqual(self.queue.prepare(batch(raw_post()))["image_batches"], [])
        self.assertEqual(self.queue.status(), {"ready": 1})
        wp = FakeWordPress()
        self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertEqual(len(wp.posts), 1)
        self.assertEqual(self.queue.status(), {"imported": 1})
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
        self.assertEqual(self.queue.status(), {"pending": 1})
        self.queue.supply_images(image_batch(second))
        self.assertEqual(self.queue.status(), {"ready": 1})
        wp = FakeWordPress()
        wp.fail_once = True
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, wp, self.root, downloader=fake_download))
        self.assertIn(f"Import of {URN} failed: RuntimeError", log.getvalue())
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
        self.assertEqual(self.queue.status(), {"ready": 1})
        with self.queue.connect() as db:
            db.execute("UPDATE images SET expires=0")
        self.assertIsNone(self.queue.claim())
        self.assertEqual(
            self.queue.prepare({"results": {}})["image_batches"], [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}]
        )

    def test_existing_wordpress_import_is_reused(self):
        self.queue.prepare(batch(raw_post()))
        wp = FakeWordPress()
        wp.posts[URN] = 52
        process_one(self.queue, wp, self.root)
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT wp_id FROM jobs").fetchone()[0], 52)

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
        self.assertEqual(self.queue.status(), {"ready": 1})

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
        self.assertEqual(self.queue.status(), {"ready": 2})

    def test_malformed_image_result_is_rejected_without_losing_valid_updates(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        good = image_batch(IMAGE)["results"][IMAGE]
        result = self.queue.supply_images(
            {"results": {IMAGE: good, "urn:li:image:Bad": {"id": "urn:li:image:Other", "status": "AVAILABLE"}}}
        )
        self.assertEqual(result["supplied_references"], 1)
        self.assertEqual(result["rejected"], [{"id": "urn:li:image:Bad", "reason": "Image result is invalid"}])
        self.assertEqual(self.queue.status(), {"ready": 1})
        with self.queue.connect() as db:
            self.assertIsNotNone(db.execute("SELECT url FROM images WHERE urn=?", (IMAGE,)).fetchone()[0])

    def test_authenticated_bridge(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        self.assertEqual(bridge_call(app, "wrong", "POST", "/prepare", batch(raw_post()))[0], "401 Unauthorized")
        self.assertEqual(self.queue.status(), {})
        self.assertEqual(bridge_call(app, token, "POST", "/prepare", batch(raw_post()))[1]["accepted"], 1)

    def test_bridge_endpoints_and_errors(self):
        token = "x" * 32
        app = build_app(self.queue, token)
        self.assertEqual(bridge_call(app, token, "GET", "/status"), ("200 OK", {}))
        self.queue.prepare(batch(raw_post()))
        self.assertEqual(bridge_call(app, token, "GET", "/status"), ("200 OK", {"ready": 1}))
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

    def test_queue_status_and_finish(self):
        self.assertEqual(self.queue.status(), {})
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.assertEqual(self.queue.status(), {"pending": 1})
        self.queue.finish(URN, 77)
        self.assertEqual(self.queue.status(), {"imported": 1})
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
        self.assertIn(f"Import of {URN} failed: RuntimeError", log.getvalue())
        self.assertEqual(self.queue.status(), {"ready": 1})
        with self.queue.connect() as db:
            job = db.execute("SELECT error, retry_at FROM jobs").fetchone()
            self.assertEqual(job["error"], "RuntimeError")
            self.assertGreater(job["retry_at"], int(time.time()))

    def test_worker_records_an_image_mismatch(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.supply_images(image_batch())
        wp = FakeWordPress()
        wp.find_image = lambda post, image, position: Attachment("urn:li:image:Wrong", 9, "https://example.test/9.jpg")
        with redirect_stdout(StringIO()):
            self.assertTrue(process_one(self.queue, wp, self.root))
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT error FROM jobs").fetchone()[0], "ValueError")
        self.assertEqual(wp.posts, {})
