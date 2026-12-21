import json
import time
import unittest
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.test_transform import IMAGE, ORG, URN, raw_post

from linkedin_mirror.__main__ import build_app
from linkedin_mirror.media import valid_download_url
from linkedin_mirror.queue import Queue
from linkedin_mirror.transform import Attachment
from linkedin_mirror.worker import process_one


def batch(*posts):
    return {"results": {post["id"]: post for post in posts}}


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
        with self.assertRaises(ValueError):
            self.queue.prepare({"results": {}, "errors": {URN: {"status": 403}}})
        with self.assertRaises(ValueError):
            self.queue.prepare({"requested_ids": [URN], "response": {"results": {}}})
        self.assertEqual(self.queue.prepare({"requested_ids": [URN], "response": batch(raw_post())})["accepted"], 1)
        self.assertFalse(valid_download_url("https://media.licdn.com.evil.example/a.jpg"))
        self.assertFalse(valid_download_url("http://media.licdn.com/a.jpg"))
        self.assertFalse(valid_download_url("https://127.0.0.1/a.jpg"))
        self.assertTrue(valid_download_url("https://media.licdn-ei.com/a.jpg"))

    def test_authenticated_bridge(self):
        token = "x" * 32
        app = build_app(self.queue, token)

        def call(auth):
            payload = json.dumps(batch(raw_post())).encode()
            status = []
            result = app(
                {
                    "HTTP_AUTHORIZATION": auth,
                    "REQUEST_METHOD": "POST",
                    "PATH_INFO": "/prepare",
                    "CONTENT_TYPE": "application/json",
                    "CONTENT_LENGTH": str(len(payload)),
                    "wsgi.input": BytesIO(payload),
                },
                lambda value, headers: status.append(value),
            )
            return status[0], json.loads(b"".join(result))

        self.assertEqual(call("Bearer wrong")[0], "401 Unauthorized")
        self.assertEqual(self.queue.status(), {})
        self.assertEqual(call("Bearer " + token)[1]["accepted"], 1)
