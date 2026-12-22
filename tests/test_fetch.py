import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from linkedin_mirror.__main__ import main
from linkedin_mirror.fetch import fetch_post
from linkedin_mirror.queue import Queue
from linkedin_mirror.wordpress import WordPressError
from tests.test_queue import batch
from tests.test_transform import IMAGE, ORG, URN, raw_post

BAD = "urn:li:share:1000000000000000002"


class FetchWordPress:
    def __init__(self):
        self.states = {}
        self.sources = {}
        self.error = None
        self.calls = []

    def post_states(self, ids):
        self.calls.append(("ids", list(ids)))
        if self.error:
            raise self.error
        return {identifier: self.states[identifier] for identifier in ids if identifier in self.states}

    def posts_for_sources(self, urns):
        self.calls.append(("urns", list(urns)))
        if self.error:
            raise self.error
        return [post for urn in urns for post in self.sources.get(urn, [])]


class FetchCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.sqlite3", ORG)
        self.wordpress = FetchWordPress()

    def tearDown(self):
        self.tmp.cleanup()

    def requests(self):
        return self.queue.status()["requests"]

    def assert_requested(self):
        self.assertEqual([row["urn"] for row in self.requests()], [URN])

    def test_unknown_or_seen_post_records_a_request(self):
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assertIn("Requested", result.message)
        self.assert_requested()

        other = "urn:li:share:1000000000000000003"
        self.queue.prepare({"results": {}, "errors": {other: {"status": 503}}})
        result = fetch_post(self.queue, self.wordpress, other)
        self.assertTrue(result.ok)
        self.assertEqual([row["urn"] for row in self.requests()], [URN, other])
        self.assertEqual(self.wordpress.calls, [])

    def test_already_requested_changes_nothing_and_exits_zero(self):
        self.queue.request(URN)
        before = self.queue.status()["requests"]
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assertIn("already requested", result.message)
        self.assertEqual(self.queue.status()["requests"], before)

    def test_queued_states_refuse(self):
        self.queue.prepare(batch(raw_post()))
        for state in ("pending", "ready", "processing"):
            with self.subTest(state=state):
                with self.queue.connect() as db:
                    db.execute("UPDATE jobs SET state=? WHERE urn=?", (state, URN))
                result = fetch_post(self.queue, self.wordpress, URN)
                self.assertFalse(result.ok)
                self.assertIn("already queued", result.message)
                self.assertIn(state, result.message)
        self.assertEqual(self.requests(), [])
        self.assertEqual(self.wordpress.calls, [])

    def test_failed_and_blocked_refuse_and_name_retry(self):
        self.queue.prepare(batch(raw_post()))
        for state in ("failed", "blocked"):
            with self.subTest(state=state):
                with self.queue.connect() as db:
                    db.execute("UPDATE jobs SET state=? WHERE urn=?", (state, URN))
                result = fetch_post(self.queue, self.wordpress, URN)
                self.assertFalse(result.ok)
                self.assertIn(state, result.message)
                self.assertIn("retry", result.message)
        self.assertEqual(self.requests(), [])

    def test_imported_post_that_still_exists_refuses_and_names_the_id(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 42)
        for status in ("pending", "draft", "publish", "future", "private"):
            with self.subTest(status=status):
                self.wordpress.states[42] = {"id": 42, "status": status, "source": URN}
                result = fetch_post(self.queue, self.wordpress, URN)
                self.assertFalse(result.ok)
                self.assertIn("42", result.message)
                self.assertIn(status, result.message)
        self.assertEqual(self.requests(), [])

    def test_imported_post_gone_or_in_trash_records_a_request(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 42)
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assertIn("gone", result.message)
        self.assert_requested()

        self.queue = Queue(self.root / "trash.sqlite3", ORG)
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 43)
        self.wordpress.states[43] = {"id": 43, "status": "trash", "source": URN}
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assertIn("trash", result.message)
        self.assertEqual([row["urn"] for row in self.queue.status()["requests"]], [URN])

    def test_imported_post_without_an_id_is_looked_up_by_source(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 42)
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET wp_id=NULL WHERE urn=?", (URN,))
        self.wordpress.sources[URN] = [{"urn": URN, "id": 42, "status": "pending"}]
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertFalse(result.ok)
        self.assertIn("42", result.message)

        self.wordpress.sources = {}
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assert_requested()

    def test_imported_post_whose_id_belongs_to_another_post_records_a_request(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 77)
        self.wordpress.states[77] = {"id": 77, "status": "publish", "source": BAD}
        result = fetch_post(self.queue, self.wordpress, URN)
        self.assertTrue(result.ok)
        self.assert_requested()

    def test_wordpress_failure_refuses_without_recording_a_request(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 42)
        self.wordpress.error = WordPressError("WordPress operation reconcile failed: permission denied")
        with self.assertRaises(WordPressError):
            fetch_post(self.queue, self.wordpress, URN)
        self.assertEqual(self.requests(), [])

    def test_invalid_urn_is_refused(self):
        for urn in ("urn:li:image:Example", "urn:li:organization:1", "https://example.test/"):
            with self.subTest(urn=urn):
                with self.assertRaises(ValueError):
                    fetch_post(self.queue, self.wordpress, urn)
        self.assertEqual(self.requests(), [])

    def test_command_prints_a_result_and_exits_by_outcome(self):
        environment = {"MIRROR_STATE_DIR": str(self.root), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch("linkedin_mirror.__main__.configured_wordpress", return_value=self.wordpress),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "fetch", URN]),
            redirect_stdout(StringIO()) as out,
            redirect_stderr(StringIO()) as err,
        ):
            self.assertEqual(main(), 0)
        self.assertIn("Requested", out.getvalue())
        self.assertEqual(err.getvalue(), "")

        self.queue.prepare(batch(raw_post()))
        with self.queue.connect() as db:
            db.execute("DELETE FROM requests")
        with (
            patch.dict(os.environ, environment, clear=False),
            patch("linkedin_mirror.__main__.configured_wordpress", return_value=self.wordpress),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "fetch", URN]),
            redirect_stdout(StringIO()) as out,
            redirect_stderr(StringIO()) as err,
        ):
            self.assertEqual(main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("already queued", err.getvalue())

    def test_command_reports_wordpress_errors_without_a_traceback(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 42)
        self.wordpress.error = WordPressError("WordPress operation reconcile failed: permission denied")
        environment = {"MIRROR_STATE_DIR": str(self.root), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch("linkedin_mirror.__main__.configured_wordpress", return_value=self.wordpress),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "fetch", URN]),
            redirect_stdout(StringIO()),
            redirect_stderr(StringIO()) as err,
        ):
            self.assertEqual(main(), 1)
        self.assertIn("permission denied", err.getvalue())
        self.assertEqual(self.requests(), [])


class FetchAnswerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.sqlite3", ORG)

    def tearDown(self):
        self.tmp.cleanup()

    def answer(self, requested, response):
        return self.queue.prepare({"requested_ids": requested, "response": response})

    def test_post_batches_group_open_requests_like_image_batches(self):
        self.assertEqual(self.queue.prepare({"results": {}})["post_batches"], [])
        urns = [f"urn:li:share:{1000000000000000100 + index}" for index in range(21)]
        for urn in urns:
            self.queue.request(urn)
        prepared = self.queue.prepare({"results": {}})
        self.assertEqual(len(prepared["post_batches"]), 2)
        self.assertEqual(prepared["post_batches"][0]["ids"], urns[:20])
        self.assertEqual(prepared["post_batches"][1]["ids"], urns[20:])
        self.assertEqual(
            prepared["post_batches"][0]["ids_query"],
            "List(" + ",".join(urn.replace(":", "%3A") for urn in urns[:20]) + ")",
        )
        self.assertEqual(self.queue.prepare({"results": {}})["post_batches"][1]["ids"], urns[20:])

        requests = self.queue.status()["requests"]
        self.assertEqual([row["urn"] for row in requests], urns)
        self.assertEqual(datetime.fromisoformat(requests[0]["requested_at"]).tzinfo, UTC)

    def test_accepted_request_queues_the_post_and_clears_the_request(self):
        self.queue.request(URN)
        prepared = self.answer([URN], batch(raw_post(images=(IMAGE,))))
        self.assertEqual(prepared["accepted"], 1)
        self.assertEqual(prepared["post_batches"], [])
        self.assertEqual(self.queue.status()["counts"], {"pending": 1})
        self.assertEqual(prepared["image_batches"], [{"ids_query": "List(urn%3Ali%3Aimage%3AExampleA)"}])

    def test_accepted_request_replaces_an_imported_job_and_its_images(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.finish(URN, 77)
        with self.queue.connect() as db:
            # Simulate stale rows that older code might have left behind.
            db.execute("INSERT INTO images (post_urn,position,urn) VALUES (?,?,?)", (URN, 1, IMAGE))
        self.queue.request(URN)

        prepared = self.answer([URN], batch(raw_post(images=(IMAGE,))))
        self.assertEqual(prepared["accepted"], 1)
        with self.queue.connect() as db:
            job = db.execute("SELECT state, wp_id, payload FROM jobs WHERE urn=?", (URN,)).fetchone()
            images = db.execute("SELECT urn, position FROM images WHERE post_urn=?", (URN,)).fetchall()
        self.assertEqual((job["state"], job["wp_id"]), ("pending", None))
        self.assertIsNotNone(job["payload"])
        self.assertEqual([tuple(row) for row in images], [(IMAGE, 1)])
        self.assertEqual(self.queue.status()["requests"], [])

    def test_an_imported_post_that_arrives_without_a_request_is_unchanged(self):
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.finish(URN, 77)
        before = self.queue.job(URN)
        prepared = self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.assertEqual(prepared["accepted"], 0)
        self.assertEqual(prepared["duplicates"], 1)
        self.assertEqual(self.queue.job(URN), before)
        with self.queue.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM images").fetchone()[0], 0)

    def test_the_routine_scenario_never_reopens_a_finished_import(self):
        # The acquisition scenario sends requested_ids for every post it finds.
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.finish(URN, 77)
        before = self.queue.job(URN)
        prepared = self.answer([URN], batch(raw_post(images=(IMAGE,))))
        self.assertEqual((prepared["accepted"], prepared["duplicates"]), (0, 1))
        self.assertEqual(self.queue.job(URN), before)
        self.answer([URN], {"results": {}, "errors": {URN: {"status": 404}}})
        self.assertEqual(self.queue.job(URN), before)
        self.assertEqual(self.queue.status()["rejected"], [])

    def test_a_requested_404_clears_the_request_and_shows_the_outcome(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 77)
        self.queue.request(URN)
        response = {"results": {}, "errors": {URN: {"status": 404, "message": "Not found"}}}
        prepared = self.answer([URN], response)
        self.assertEqual(prepared["not_found"], [URN])
        self.assertEqual(self.queue.status()["requests"], [])
        self.assertEqual(self.queue.job(URN)["state"], "imported")
        self.assertEqual(self.queue.job(URN)["wp_id"], 77)
        self.assertEqual(
            self.queue.status()["rejected"],
            [{"urn": URN, "reason": "LinkedIn reports the requested post no longer exists", "seen": 1}],
        )

    def test_a_requested_reshare_is_skipped_and_the_old_import_survives(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 77)
        self.queue.request(URN)
        response = batch(raw_post(reshareContext={"parent": "urn:li:share:5"}))
        prepared = self.answer([URN], response)
        self.assertEqual(prepared["skipped"], 1)
        self.assertEqual(self.queue.status()["requests"], [])
        self.assertEqual(self.queue.job(URN)["state"], "imported")
        self.assertEqual(
            self.queue.status()["rejected"],
            [],
        )
        with self.queue.connect() as db:
            self.assertEqual(
                db.execute("SELECT outcome FROM seen_posts WHERE urn=?", (URN,)).fetchone()[0],
                "skipped",
            )

    def test_a_temporary_error_keeps_the_request_and_the_old_import(self):
        self.queue.prepare(batch(raw_post()))
        self.queue.finish(URN, 77)
        for response in (
            {"results": {}, "errors": {URN: {"status": 429}}},
            {"results": {}, "errors": {URN: {"status": 503}}},
            {"results": {}, "errors": {URN: {"message": "No status"}}},
            {"results": {}},
        ):
            with self.subTest(response=response):
                self.queue.request(URN)
                self.answer([URN], response)
                self.assertEqual([row["urn"] for row in self.queue.status()["requests"]], [URN])
                self.assertEqual(self.queue.job(URN)["state"], "imported")
                self.assertEqual(self.queue.job(URN)["wp_id"], 77)

    def test_a_non_requested_404_is_still_not_recorded(self):
        prepared = self.queue.prepare({"results": {}, "errors": {BAD: {"status": 404}}})
        self.assertEqual(prepared["not_found"], [BAD])
        self.assertEqual(self.queue.status()["rejected"], [])

    def test_status_reports_open_requests_without_changing_their_order(self):
        other = "urn:li:share:1000000000000000003"
        self.queue.request(other)
        self.queue.request(URN)
        with self.queue.connect() as db:
            db.execute("UPDATE requests SET requested_at=10 WHERE urn=?", (URN,))
            db.execute("UPDATE requests SET requested_at=20 WHERE urn=?", (other,))
        requests = self.queue.status()["requests"]
        self.assertEqual([row["urn"] for row in requests], [URN, other])
        self.assertEqual(json.loads(json.dumps(requests[0]))["urn"], URN)


if __name__ == "__main__":
    unittest.main()
