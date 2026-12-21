import io
import socket
import time
import unittest
from email.message import Message
from time import monotonic
from unittest.mock import patch

from linkedin_mirror.page_titles import MAX_HTML_BYTES, fetch_html

URL = "http://example.test/page"


class FakeResponse:
    def __init__(self, status, body=b"", content_type="text/html", charset=None, location=None):
        self.status = status
        self.stream = io.BytesIO(body)
        self.headers = Message()
        value = content_type
        if charset:
            value += f"; charset={charset}"
        self.headers["Content-Type"] = value
        if location:
            self.headers["Location"] = location

    def read1(self, size):
        return self.stream.read(size)

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class FakeSocket:
    def settimeout(self, timeout):
        pass

    def connect(self, address):
        pass

    def close(self):
        pass


class FakeConnection:
    response = None

    def __init__(self, host, port, timeout=None):
        self.sock = None
        self.closed = False

    def request(self, method, path, headers=None):
        self.path = path

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def addresses(*hosts):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (host, 80)) for host in hosts]


class FetchHtmlTests(unittest.TestCase):
    def fetch(self, response, hosts=("93.184.216.34",)):
        FakeConnection.response = response
        with (
            patch("linkedin_mirror.page_titles.socket.getaddrinfo", return_value=addresses(*hosts)),
            patch("linkedin_mirror.page_titles.socket.socket", return_value=FakeSocket()),
            patch("linkedin_mirror.page_titles.http.client.HTTPConnection", FakeConnection),
        ):
            return fetch_html(URL, 5)

    def test_non_html_content_type_is_ignored(self):
        self.assertEqual(self.fetch(FakeResponse(200, b"{}", "application/json")), (None, ""))

    def test_body_is_capped(self):
        body = b"<p>" + b"a" * MAX_HTML_BYTES
        location, text = self.fetch(FakeResponse(200, body))
        self.assertIsNone(location)
        self.assertEqual(len(text), MAX_HTML_BYTES)

    def test_declared_charset_is_used(self):
        self.assertEqual(
            self.fetch(FakeResponse(200, "café".encode("iso-8859-1"), charset="iso-8859-1")), (None, "café")
        )

    def test_unknown_charset_falls_back_to_utf8(self):
        self.assertEqual(self.fetch(FakeResponse(200, b"fine", charset="x-unknown")), (None, "fine"))

    def test_redirect_location_is_returned(self):
        response = FakeResponse(302, location="https://example.test/moved")
        self.assertEqual(self.fetch(response), ("https://example.test/moved", ""))

    def test_private_addresses_are_refused(self):
        with self.assertRaisesRegex(OSError, "No reachable public page address"):
            self.fetch(FakeResponse(200), hosts=("127.0.0.1",))

    def test_slow_lookup_is_bounded_by_the_timeout(self):
        def slow_lookup(*args, **kwargs):
            time.sleep(0.5)
            return addresses("93.184.216.34")

        started = monotonic()
        with (
            patch("linkedin_mirror.page_titles.socket.getaddrinfo", side_effect=slow_lookup),
            patch("linkedin_mirror.page_titles.socket.socket") as connect,
        ):
            with self.assertRaisesRegex(TimeoutError, "Page fetch timed out"):
                fetch_html(URL, 0.05)
            connect.assert_not_called()
        self.assertLess(monotonic() - started, 0.4)
