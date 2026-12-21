import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from linkedin_mirror.queue import Queue
from linkedin_mirror.worker import process_one
from tests.test_queue import FakeWordPress, image_batch
from tests.test_transform import IMAGE, ORG, URN, raw_post


def batch(*posts):
    return {"results": {post["id"]: post for post in posts}}


class WorkerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.sqlite3", ORG)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_inconsistent_image_manifest_is_recorded_not_left_processing(self):
        # The stored job expects one image but the image rows are gone. The
        # worker must record the failure and move on, not die or leave the job
        # claimed as 'processing' for ever.
        self.queue.prepare(batch(raw_post(images=(IMAGE,))))
        self.queue.supply_images(image_batch())
        with self.queue.connect() as db:
            db.execute("DELETE FROM images")
        with redirect_stdout(StringIO()) as log:
            self.assertTrue(process_one(self.queue, FakeWordPress(), self.root))
        with self.queue.connect() as db:
            job = db.execute("SELECT state, attempts, error FROM jobs").fetchone()
        self.assertIn(job["state"], ("pending", "ready"))
        self.assertEqual(job["attempts"], 1)
        self.assertTrue(job["error"].startswith("import: ValueError"), job["error"])
        self.assertIn(f"Import of {URN} failed: import: ValueError", log.getvalue())

    def test_a_failure_before_claiming_a_job_stops_the_worker_without_raising(self):
        with patch.object(self.queue, "claim", side_effect=RuntimeError("database is locked")):
            with redirect_stdout(StringIO()) as log:
                self.assertFalse(process_one(self.queue, FakeWordPress(), self.root))
        self.assertIn("Worker stopped before claiming a job: import: RuntimeError", log.getvalue())


if __name__ == "__main__":
    unittest.main()
