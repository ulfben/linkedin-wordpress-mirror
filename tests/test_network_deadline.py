import socket
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from linkedin_mirror.media import download_image
from linkedin_mirror.page_titles import fetch_html


class TrickleServer:
    """One-connection HTTP server that can send its response very slowly."""

    def __init__(self, header, first=b"", rest=b"", delay=0.0, trickle_header=False):
        self._header = header
        self._first = first
        self._rest = rest
        self._delay = delay
        self._trickle_header = trickle_header
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self._listener.settimeout(2)
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        try:
            connection, _ = self._listener.accept()
        except OSError:
            return
        with connection:
            try:
                connection.recv(65536)
                if self._trickle_header:
                    for byte in self._header:
                        connection.sendall(bytes([byte]))
                        time.sleep(self._delay)
                else:
                    connection.sendall(self._header)
                if self._first:
                    connection.sendall(self._first)
                for byte in self._rest:
                    connection.sendall(bytes([byte]))
                    time.sleep(self._delay)
            except OSError:
                pass

    def close(self):
        self._listener.close()
        self._thread.join(2)


def mapping(port):
    return [
        (
            socket.AF_INET,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            ("127.0.0.1", port),
        )
    ]


class DeadlineTests(unittest.TestCase):
    def test_trickled_page_headers_stop_at_the_deadline(self):
        raw = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nX-Slow: " + b"a" * 200 + b"\r\n\r\n<html>"
        server = TrickleServer(raw, delay=0.01, trickle_header=True)
        try:
            started = monotonic()
            with (
                patch("linkedin_mirror.http.socket.getaddrinfo", return_value=mapping(server.port)),
                patch("linkedin_mirror.page_titles.public_address", return_value=True),
            ):
                with self.assertRaisesRegex(TimeoutError, "Page fetch timed out"):
                    fetch_html("http://example.test/page", 0.2)
            self.assertLess(monotonic() - started, 0.4)
        finally:
            server.close()

    def test_partial_image_download_leaves_no_file(self):
        body = b"\xff\xd8\xff" + b"jpeg body" * 500
        header = (
            b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n"
        )
        server = TrickleServer(header, first=body[:32], rest=body[32:], delay=0.01)
        try:
            with TemporaryDirectory() as directory:
                target = Path(directory)
                started = monotonic()
                with (
                    patch("linkedin_mirror.http.socket.getaddrinfo", return_value=mapping(server.port)),
                    patch("linkedin_mirror.media.valid_download_url", return_value=True),
                ):
                    with self.assertRaisesRegex(TimeoutError, "Image download timed out"):
                        download_image("http://example.test/image.jpg", target, timeout=0.2)
                self.assertLess(monotonic() - started, 0.4)
                self.assertEqual(list(target.iterdir()), [])
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
