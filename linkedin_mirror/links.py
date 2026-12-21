import logging
import re
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from .http import request_without_redirects
from .page_titles import PageHeadline, fetch_html
from .text import URL_PATTERN, html_inline, html_text

TRACKING = re.compile(r"^(?:utm_.*|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid)$", re.IGNORECASE)
SITE_TITLE_SEPARATOR = re.compile(r"\s+[-\u2013\u2014|]\s+")
TITLE_TRAILING_PUNCTUATION = " .!?:;,\u2026"
ERROR_PAGE_TITLES = frozenset(
    {
        "error",
        "an error has occurred",
        "not found",
        "page not found",
        "404",
        "403",
        "forbidden",
        "access denied",
        "sign in",
        "log in",
        "just a moment",
        "attention required",
    }
)
LINK_TIMEOUT = 5.0
POST_LINK_BUDGET = 30.0
LINK_BUDGET_MESSAGE = "Link resolution reached its 30 second budget; remaining links keep their shortened URLs"

logger = logging.getLogger(__name__)


def clean_url(value: str) -> str:
    candidate = "https://" + value if value.lower().startswith("www.") else value
    try:
        url = urlsplit(candidate)
        if url.scheme not in ("http", "https") or not url.hostname:
            return value
        pairs = parse_qsl(url.query, keep_blank_values=True)
        retained = [(k, v) for k, v in pairs if not TRACKING.fullmatch(k)]
        if retained != pairs:
            return urlunsplit(url._replace(query=urlencode(retained)))
        return candidate
    except ValueError:
        return value


def redirect_response(url: str, timeout: float) -> tuple[str | None, str]:
    try:
        with request_without_redirects(url, timeout) as response:
            return response.headers.get("Location"), response.read(256_000).decode("utf-8", "replace")
    except HTTPError as exc:
        with exc:
            if 300 <= exc.code < 400:
                return exc.headers.get("Location"), ""
        raise


class Interstitial(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.destination = None
        self.refresh = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "a" and values.get("data-tracking-control-name") == "external_url_click":
            self.destination = values.get("href")
        if tag == "meta" and (values.get("http-equiv") or "").lower() == "refresh":
            match = re.search(r"\burl\s*=\s*(.+)", values.get("content") or "", re.I)
            if match:
                self.refresh = match[1].strip(" '\"")


def resolve_url(value: str, fetch=redirect_response, deadline: float | None = None) -> str:
    if not re.match(r"^https?://lnkd\.in/", value, re.I):
        return clean_url(value)
    deadline = deadline if deadline is not None else monotonic() + 15
    current = value
    try:
        for _ in range(5):
            url = urlsplit(current)
            if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password:
                break
            safety = url.hostname in ("linkedin.com", "www.linkedin.com") and url.path.startswith("/safety/go")
            if url.hostname != "lnkd.in" and not safety:
                return clean_url(current)
            if url.port not in (None, 443, 80):
                break
            if safety:
                target = dict(parse_qsl(url.query)).get("url")
                if target:
                    current = target
                    continue
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            location, body = fetch(current, min(5, remaining))
            if location:
                current = urljoin(current, location)
                continue
            page = Interstitial()
            page.feed(body)
            target = page.destination or page.refresh
            if not target:
                match = re.search(
                    r"(?:window\.)?location(?:\.href)?\s*=\s*['\"]([^'\"]+)['\"]|(?:window\.)?location\.(?:replace|assign)\s*\(\s*['\"]([^'\"]+)['\"]",
                    body,
                    re.I,
                )
                target = next((part for part in match.groups() if part), None) if match else None
            if not target:
                break
            current = urljoin(current, unescape(target))
    except (ValueError, URLError, HTTPException, OSError, AssertionError):
        pass
    return value


def is_error_page_title(title: str) -> bool:
    """Whether a page title looks like an error or access gate rather than content."""
    normalized = " ".join(title.split())
    headline = SITE_TITLE_SEPARATOR.split(normalized, maxsplit=1)[0]
    return headline.rstrip(TITLE_TRAILING_PUNCTUATION).casefold() in ERROR_PAGE_TITLES


def resolve_link(
    value: str, fetch=redirect_response, page_fetch=fetch_html, deadline: float | None = None
) -> tuple[str, str]:
    deadline = deadline if deadline is not None else monotonic() + 15
    destination = resolve_url(value, fetch=fetch, deadline=deadline)
    if not re.match(r"^https?://lnkd\.in/", value, re.I) or destination == value:
        return destination, value

    # A resolved URL is already a useful label when its page is unavailable.
    current = destination
    try:
        for _ in range(5):
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            location, body = page_fetch(current, min(5, remaining))
            if location:
                current = urljoin(current, location)
                continue
            if not body:
                break
            page = PageHeadline()
            page.feed(body)
            destination = clean_url(current)
            headline = page.headline()
            if is_error_page_title(headline):
                headline = ""
            return destination, headline or destination
    except (ValueError, HTTPException, OSError, AssertionError):
        pass
    return destination, destination


def link_resolver(deadline: float | None = None):
    """Resolve shortened links with a per-link limit and one budget per post."""
    deadline = monotonic() + POST_LINK_BUDGET if deadline is None else deadline
    capped = False

    def resolve(value: str) -> tuple[str, str]:
        nonlocal capped
        now = monotonic()
        if now >= deadline:
            if not capped:
                logger.warning(LINK_BUDGET_MESSAGE)
                capped = True
            return value, value
        result = resolve_link(value, deadline=min(deadline, now + LINK_TIMEOUT))
        if not capped and monotonic() >= deadline:
            logger.warning(LINK_BUDGET_MESSAGE)
            capped = True
        return result

    return resolve


def linkify(line: str, resolver=resolve_link) -> str:
    parts = []
    cursor = 0
    for match in URL_PATTERN.finditer(line):
        if match.start() and (line[match.start() - 1].isalnum() or line[match.start() - 1] in "_@"):
            continue
        url = match.group()
        trailing = ""
        while url and (url[-1] in ".,!?;:" or (url.endswith(")") and url.count(")") > url.count("("))):
            trailing = url[-1] + trailing
            url = url[:-1]
        if not url:
            continue
        parts.append(html_inline(line[cursor : match.start()]))
        resolved = resolver(url)
        destination, label = (resolved, url) if isinstance(resolved, str) else resolved
        parts.append(f'<a href="{html_text(destination)}">{html_inline(label)}</a>{html_inline(trailing)}')
        cursor = match.end()
    parts.append(html_inline(line[cursor:]))
    return "".join(parts)
