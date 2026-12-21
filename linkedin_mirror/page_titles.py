import http.client
import socket
import ssl
from html.parser import HTMLParser
from ipaddress import ip_address, ip_network
from time import monotonic
from urllib.parse import quote, urlsplit

from .http import Deadline, resolve_addresses

MAX_HTML_BYTES = 512_000

# IPv6 forms that embed or translate another address. They are not a direct
# public destination, and some Python versions still call them global.
NON_PUBLIC_V6 = (
    ip_network("2002::/16"),  # 6to4
    ip_network("2001::/32"),  # Teredo
    ip_network("64:ff9b::/96"),  # NAT64
    ip_network("64:ff9b:1::/48"),  # Local-use NAT64
)


def public_address(address: str) -> bool:
    ip = ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    if ip.version == 6 and any(ip in network for network in NON_PUBLIC_V6):
        return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def fetch_html(url: str, timeout: float) -> tuple[str | None, str]:
    """Fetch bounded HTML from a public HTTP(S) address, without following redirects."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise ValueError("Invalid page URL")
    port = 443 if parts.scheme == "https" else 80
    if parts.port not in (None, port):
        raise ValueError("Unsupported page port")
    host = parts.hostname.encode("idna").decode("ascii")
    deadline = monotonic() + timeout
    message = "Page fetch timed out"
    addresses = resolve_addresses(host, port, deadline, message)

    for family, kind, protocol, _, address in addresses:
        host_address = address[0]
        if not isinstance(host_address, str) or not public_address(host_address):
            continue
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError(message)
        # Connect to the checked address itself. TLS still verifies the original
        # hostname, so a DNS change cannot redirect this connection internally.
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(remaining)
            sock.connect(address)
            if parts.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError(message)
                sock.settimeout(remaining)
        except OSError as exc:
            sock.close()
            if monotonic() >= deadline or isinstance(exc, TimeoutError):
                raise TimeoutError(message) from None
            continue
        break
    else:
        raise OSError("No reachable public page address")

    guard = Deadline(sock, deadline, message)
    connection_type = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(host, port, timeout=guard.remaining)
    connection.sock = sock
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    if parts.query:
        path += "?" + quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
    try:
        try:
            connection.request(
                "GET",
                path,
                headers={"User-Agent": "LinkedInWordPressMirror/0.1", "Accept": "text/html,application/xhtml+xml"},
            )
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as exc:
            if guard.expired() or isinstance(exc, TimeoutError):
                raise TimeoutError(message) from None
            raise
        if guard.expired():
            response.close()
            raise TimeoutError(message)
        with response:
            if 300 <= response.status < 400:
                return response.getheader("Location"), ""
            if response.status != 200 or response.headers.get_content_type() not in (
                "text/html",
                "application/xhtml+xml",
            ):
                return None, ""
            body = bytearray()
            while len(body) < MAX_HTML_BYTES:
                guard.check()
                try:
                    chunk = response.read1(min(65536, MAX_HTML_BYTES - len(body)))
                except (OSError, http.client.HTTPException) as exc:
                    if guard.expired() or isinstance(exc, TimeoutError):
                        raise TimeoutError(message) from None
                    raise
                if not chunk:
                    break
                body.extend(chunk)
            encoding = response.headers.get_content_charset() or "utf-8"
            try:
                return None, body.decode(encoding, "replace")
            except LookupError:
                return None, body.decode("utf-8", "replace")
    finally:
        guard.cancel()
        connection.close()


class PageHeadline(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.social_title = ""
        self.heading = ""
        self.document_title = ""
        self.active = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            values = dict(attrs)
            if (values.get("property") or "").lower() == "og:title":
                self.social_title = values.get("content") or ""
        elif tag in ("h1", "title") and self.active is None:
            self.active = tag
            self.text = []

    def handle_data(self, data):
        if self.active:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == self.active:
            value = "".join(self.text).strip()
            if tag == "h1" and not self.heading:
                self.heading = value
            elif tag == "title":
                self.document_title = value
            self.active = None

    def headline(self) -> str:
        for value in (self.heading, self.social_title, self.document_title):
            normalized = " ".join(value.split())
            if normalized and len(normalized) <= 300:
                return normalized
        return ""
