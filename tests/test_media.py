import io
import time
import unittest
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from linkedin_mirror.media import download_image

URL = "https://media.licdn.com/example.jpg"


class FakeResponse:
    def __init__(self, body):
        self.stream = io.BytesIO(body)

    def read(self, size=-1):
        return self.stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class SlowAfterHeader(FakeResponse):
    def __init__(self, body, delay):
        super().__init__(body)
        self.delay = delay
        self.calls = 0

    def read(self, size=-1):
        self.calls += 1
        if self.calls > 1:
            time.sleep(self.delay)
        return super().read(size)


class FakeRequester:
    def __init__(self, *results):
        self.results = list(results)

    def __call__(self, url, timeout=None, message=None):
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def redirect(location, code=302):
    headers = Message()
    headers["Location"] = location
    return HTTPError(URL, code, "Found", headers, None)


class DownloadImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.directory = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def download(self, *results, limit=25 * 1024 * 1024, timeout=60):
        requester = FakeRequester(*results)
        with patch("linkedin_mirror.media.request_without_redirects", requester):
            return download_image(URL, self.directory, limit=limit, timeout=timeout)

    def test_redirect_to_another_host_is_refused(self):
        with self.assertRaisesRegex(ValueError, "outside the permitted LinkedIn CDN hosts"):
            self.download(redirect("https://example.test/example.jpg"))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_too_many_redirects(self):
        with self.assertRaisesRegex(ValueError, "Too many image redirects"):
            self.download(*(redirect(URL) for _ in range(4)))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_oversized_body_is_removed(self):
        with self.assertRaisesRegex(ValueError, "configured download size limit"):
            self.download(FakeResponse(b"\xff\xd8\xff" + b"x" * 100), limit=50)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_body_without_an_image_signature_is_removed(self):
        with self.assertRaisesRegex(ValueError, "Unsupported image signature"):
            self.download(FakeResponse(b"this is not an image"))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_slow_body_is_bounded_and_its_file_is_removed(self):
        body = b"\xff\xd8\xff" + b"x" * 1000
        with self.assertRaisesRegex(TimeoutError, "Image download timed out"):
            self.download(SlowAfterHeader(body, 0.2), timeout=0.05)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_downloaded_image_is_named_by_its_signature(self):
        body = b"\xff\xd8\xff" + b"jpeg body"
        path, extension = self.download(FakeResponse(body))
        self.assertEqual(extension, "jpg")
        self.assertEqual(path.parent, self.directory)
        self.assertEqual(path.suffix, ".jpg")
        self.assertEqual(path.read_bytes(), body)
        self.assertEqual(list(self.directory.iterdir()), [path])
