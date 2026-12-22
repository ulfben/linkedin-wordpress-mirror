import http.client
import queue
import socket
import ssl
import threading
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit

USER_AGENT = "LinkedInWordPressMirror/0.1"


def _shut_down(sock) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except (OSError, AttributeError):
        pass


class Deadline:
    """Shut a socket down when an absolute deadline passes.

    Socket timeouts apply to one operation at a time, so a server that
    trickles bytes can hold a request open well past its budget. A timer that
    shuts the socket down bounds the whole exchange instead.
    """

    def __init__(self, sock, deadline: float, message: str = "Request timed out"):
        self.deadline = deadline
        self.message = message
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(message)
        self._timer = threading.Timer(remaining, _shut_down, (sock,))
        self._timer.daemon = True
        self._timer.start()

    @property
    def remaining(self) -> float:
        return max(0.001, self.deadline - monotonic())

    def cancel(self) -> None:
        self._timer.cancel()

    def expired(self) -> bool:
        return monotonic() >= self.deadline

    def check(self) -> None:
        if self.expired():
            raise TimeoutError(self.message)


def _timed_out(exc: BaseException, deadline: float) -> bool:
    return monotonic() >= deadline or isinstance(exc, TimeoutError)


def resolve_addresses(host: str, port: int, deadline: float, message: str) -> list[tuple]:
    """Resolve on a daemon thread, so a stuck resolver cannot outlast the budget.

    concurrent.futures joins its workers at interpreter exit, so a resolver
    stuck in a system call would still delay shutdown. A daemon thread and a
    queue let the caller abandon the lookup and return.
    """
    result: queue.Queue = queue.Queue(maxsize=1)

    def lookup() -> None:
        try:
            result.put(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except BaseException as exc:  # handed to the waiting thread
            result.put(exc)

    threading.Thread(target=lookup, name="network-lookup", daemon=True).start()
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError(message)
    try:
        outcome = result.get(timeout=remaining)
    except queue.Empty:
        raise TimeoutError(message) from None
    if isinstance(outcome, BaseException):
        raise outcome
    return outcome


def tls_context() -> ssl.SSLContext:
    """Verify certificates and require TLS 1.2, whatever the system's defaults are."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _connect_socket(host: str, port: int, scheme: str, deadline: float, message: str) -> socket.socket:
    addresses = resolve_addresses(host, port, deadline, message)
    for family, kind, protocol, _, address in addresses:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(message)
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
            if scheme == "https":
                sock = tls_context().wrap_socket(sock, server_hostname=host)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError(message)
                sock.settimeout(remaining)
            return sock
        except OSError as exc:
            sock.close()
            if _timed_out(exc, deadline):
                raise TimeoutError(message) from None
    raise OSError("No reachable address")


class Response:
    """An HTTP response that keeps its deadline active until it is closed."""

    def __init__(self, connection, response, deadline: Deadline):
        self._connection = connection
        self._response = response
        self._deadline = deadline

    @property
    def status(self) -> int:
        return self._response.status

    @property
    def reason(self) -> str:
        return self._response.reason

    @property
    def headers(self):
        return self._response.headers

    def read(self, amount: int = -1) -> bytes:
        try:
            data = self._response.read(amount)
        except (OSError, http.client.HTTPException) as exc:
            if _timed_out(exc, self._deadline.deadline):
                raise TimeoutError(self._deadline.message) from None
            raise
        self._deadline.check()
        return data

    def read1(self, amount: int = -1) -> bytes:
        try:
            return self._response.read1(amount)
        except (OSError, http.client.HTTPException) as exc:
            if _timed_out(exc, self._deadline.deadline):
                raise TimeoutError(self._deadline.message) from None
            raise

    def getheader(self, name, default=None):
        return self._response.getheader(name, default)

    def check(self) -> None:
        self._deadline.check()

    def close(self) -> None:
        try:
            close = getattr(self._response, "close", None)
            if close is not None:
                close()
        finally:
            self._deadline.cancel()
            self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def request_without_redirects(url: str, timeout: float, message: str = "Request timed out") -> Response:
    """Open a URL without following redirects, under one absolute deadline."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Invalid request URL")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    host = parts.hostname.encode("idna").decode("ascii")
    deadline = monotonic() + timeout
    if deadline - monotonic() <= 0:
        raise TimeoutError(message)
    sock = _connect_socket(host, port, parts.scheme, deadline, message)
    try:
        guard = Deadline(sock, deadline, message)
        connection_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        connection = connection_type(host, port, timeout=guard.remaining)
        connection.sock = sock
        try:
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
            connection.request("GET", path, headers={"User-Agent": USER_AGENT})
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            guard.cancel()
            if _timed_out(exc, deadline):
                raise TimeoutError(message) from None
            raise
        except BaseException:
            guard.cancel()
            raise
        if guard.expired():
            response.close()
            guard.cancel()
            raise TimeoutError(message)
        if response.status >= 300:
            guard.cancel()
            headers = response.headers
            reason = response.reason
            connection.close()
            raise HTTPError(url, response.status, reason, headers, None)
        return Response(connection, response, guard)
    except BaseException:
        sock.close()
        raise
