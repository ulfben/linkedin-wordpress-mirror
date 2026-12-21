import json
import logging
import re
from dataclasses import dataclass
from html import escape, unescape
from html.parser import HTMLParser
from http.client import HTTPException
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .model import ORGANIZATION_URN, Post
from .page_titles import PageHeadline, fetch_html

RESERVED = r"[|{}@\[\]()<>#\\*_~]"
LITTLE = re.compile(
    rf"\\({RESERVED})|@(?:\[((?:\\.|[^\\\]])*)\]\s*)?\((urn:li:[^)]+)\)"
    r"|\{hashtag\|\\?([#＃])\|((?:\\.|[^\\}])*)\}"
)
URL_PATTERN = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
TRACKING = re.compile(r"^(?:utm_.*|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid)$", re.IGNORECASE)
PLAIN_PARAGRAPH = re.compile(r"<!-- wp:paragraph -->\n<p>(.*?)</p>\n<!-- /wp:paragraph -->", re.DOTALL)
EMBED_ATTRIBUTES = re.compile(r"<!-- wp:embed (\{.*?\}) -->", re.DOTALL)
HTML_LINK = re.compile(r'<a href="([^"]+)">[^<]*</a>')
LINE_END = re.compile(r"\s*(?:[.,!?;:]\s*)?(?=<br\s*/?>|$)")
LINK_TIMEOUT = 5.0
POST_LINK_BUDGET = 30.0
LINK_BUDGET_MESSAGE = "Link resolution reached its 30 second budget; remaining links keep their shortened URLs"

logger = logging.getLogger(__name__)
BOUNDARY_BREAKS = re.compile(r"^(?:\s|<br\s*/?>)+|(?:\s|<br\s*/?>)+$", re.I)


@dataclass(frozen=True)
class Mention:
    text: str
    urn: str


def little_tokens(value: str) -> list[str | Mention]:
    tokens: list[str | Mention] = []
    text: list[str] = []
    cursor = 0
    for match in LITTLE.finditer(value):
        text.append(value[cursor : match.start()])
        escaped, fallback, urn, sign, tag = match.groups()
        if escaped is not None:
            text.append(escaped)
        elif urn is not None and fallback is not None:
            if text:
                tokens.append("".join(text))
                text.clear()
            tokens.append(Mention(re.sub(rf"\\({RESERVED})", r"\1", fallback), re.sub(rf"\\({RESERVED})", r"\1", urn)))
        elif urn is not None:
            text.append(match.group())
        else:
            text.append(sign + re.sub(rf"\\({RESERVED})", r"\1", tag))
        cursor = match.end()
    text.append(value[cursor:])
    tokens.append("".join(text))
    return tokens


def parse_little(value: str) -> str:
    return "".join(token.text if isinstance(token, Mention) else token for token in little_tokens(value))


def person_tag_list(tokens: list[str | Mention]) -> bool:
    """Only a standalone paragraph of recognized person mentions and whitespace."""
    mentions = [token for token in tokens if isinstance(token, Mention)]
    return (
        bool(mentions)
        and all(re.fullmatch(r"urn:li:person:[A-Za-z0-9_-]+", mention.urn) for mention in mentions)
        and all(not token.strip() for token in tokens if isinstance(token, str))
    )


def render_tokens(tokens: list[str | Mention], resolver) -> str:
    parts = []
    for token in tokens:
        if isinstance(token, str):
            parts.append("<br />".join(linkify(line, resolver) for line in token.split("\n")))
        elif ORGANIZATION_URN.fullmatch(token.urn):
            organization_id = token.urn.rsplit(":", 1)[1]
            parts.append(f'<a href="https://www.linkedin.com/company/{organization_id}/">{html_inline(token.text)}</a>')
        else:
            parts.append(html_inline(token.text))
    return "".join(parts)


def html_text(value: str) -> str:
    return escape(value, quote=True).replace("&#x27;", "&#39;")


def html_inline(value: str) -> str:
    """Text for HTML content: square brackets must not become a shortcode."""
    return html_text(value).replace("[", "&#91;").replace("]", "&#93;")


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


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def redirect_response(url: str, timeout: float) -> tuple[str | None, str]:
    request = Request(url, headers={"User-Agent": "LinkedInWordPressMirror/0.1"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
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
            return destination, page.headline() or destination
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


def youtube_video_url(value: str) -> str | None:
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or parts.username or parts.password or parts.port is not None:
            return None
        host = parts.hostname
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        path = parts.path.strip("/").split("/")
        video = None
        if host == "youtu.be" and len(path) == 1:
            video = path[0]
        elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
            if path == ["watch"]:
                video = params.get("v")
            elif len(path) == 2 and path[0] in ("shorts", "live", "embed"):
                video = path[1]
        if not video or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
            return None
        playback = [(key, value) for key, value in params.items() if key in ("t", "start", "end", "list", "index")]
        return "https://www.youtube.com/watch?" + urlencode([("v", video), *playback])
    except ValueError:
        return None


def youtube_embed_block(url: str) -> str:
    aspect = "wp-embed-aspect-16-9 wp-has-aspect-ratio"
    attrs = {"url": url, "type": "video", "providerNameSlug": "youtube", "responsive": True, "className": aspect}
    serialized = json.dumps(attrs, separators=(",", ":")).replace("&", r"\u0026")
    return (
        f"<!-- wp:embed {serialized} -->\n"
        f'<figure class="wp-block-embed is-type-video is-provider-youtube wp-block-embed-youtube {aspect}">'
        f'<div class="wp-block-embed__wrapper">\n{html_inline(url)}\n</div></figure>\n<!-- /wp:embed -->'
    )


def paragraph_block(html: str) -> str:
    return f"<!-- wp:paragraph -->\n<p>{html}</p>\n<!-- /wp:paragraph -->"


def embed_youtube_links(content: str) -> str:
    """Convert YouTube anchors inside ordinary imported paragraph blocks."""
    existing = set()
    for embed in EMBED_ATTRIBUTES.finditer(content):
        try:
            url = youtube_video_url(json.loads(embed.group(1)).get("url", ""))
            if url:
                existing.add(url)
        except (ValueError, AttributeError, TypeError):
            continue

    def replace_paragraph(match):
        html = match.group(1)
        blocks = []
        embedded = set()
        inline = []
        cursor = 0
        for link in HTML_LINK.finditer(html):
            url = youtube_video_url(unescape(link.group(1)))
            if not url or url in existing:
                continue
            trailing = LINE_END.match(html, link.end())
            if not trailing:
                # Preserve links that are part of a sentence and add the player
                # after the paragraph instead of interrupting the sentence.
                inline.append(url)
                continue
            text = BOUNDARY_BREAKS.sub("", html[cursor : link.start()])
            if text:
                blocks.append(paragraph_block(text))
            if url not in embedded:
                blocks.append(youtube_embed_block(url))
                embedded.add(url)
            cursor = trailing.end()
        if cursor:
            remaining = BOUNDARY_BREAKS.sub("", html[cursor:])
            if remaining:
                blocks.append(paragraph_block(remaining))
        else:
            blocks.append(match.group())
        for url in dict.fromkeys(inline):
            if url not in embedded:
                blocks.append(youtube_embed_block(url))
        return "\n\n".join(blocks)

    return PLAIN_PARAGRAPH.sub(replace_paragraph, content)


@dataclass(frozen=True)
class Attachment:
    urn: str
    id: int
    url: str


def image_block(attachment: Attachment, alt: str) -> str:
    if attachment.id <= 0 or not re.match(r"https?://[^\s]+\Z", attachment.url, re.I):
        raise ValueError("Invalid WordPress media response")
    url = html_text(attachment.url)
    return (
        f'<!-- wp:image {{"id":{attachment.id},"sizeSlug":"full","linkDestination":"media"}} -->\n'
        f'<figure class="wp-block-image size-full"><a href="{url}"><img src="{url}" '
        f'alt="{html_text(alt)}" class="wp-image-{attachment.id}"/></a></figure>\n<!-- /wp:image -->'
    )


def post_title(paragraphs: list[str]) -> str:
    if not paragraphs:
        return "LinkedIn post"
    lines = [line.strip() for line in parse_little(paragraphs[0]).split("\n") if line.strip()]
    if not lines:
        return "LinkedIn post"
    title = lines[0]
    # A short opening such as "Come Join US!" is sometimes followed by the
    # actual heading on the next line of the same paragraph.
    if len(title.split()) <= 3 and len(lines) > 1 and len(lines[1]) >= 20 and not URL_PATTERN.match(lines[1]):
        title += " – " + lines[1]
    return title if len(title) <= 100 else title[:100].rsplit(" ", 1)[0].rstrip() + "…"


def render_post(
    post: Post, attachments: list[Attachment], resolver=None, *, omit_trailing_people=True
) -> tuple[str, str, int | None]:
    if [image.urn for image in post.images] != [attachment.urn for attachment in attachments]:
        raise ValueError("Imported images are incomplete or out of order")
    normalized = post.commentary.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [p for p in re.split(r"\n(?:[^\S\n]*\n)+", normalized) if p.strip()]
    tokens = [little_tokens(paragraph) for paragraph in paragraphs]
    if omit_trailing_people:
        while tokens and person_tag_list(tokens[-1]):
            tokens.pop()
            paragraphs.pop()
    resolver = resolver or link_resolver()
    blocks = []
    for paragraph in tokens:
        html = render_tokens(paragraph, resolver)
        blocks.append(embed_youtube_links(paragraph_block(html)))
    blocks.extend(image_block(attachment, ref.alt) for ref, attachment in zip(post.images, attachments, strict=True))
    blocks.append(
        '<!-- wp:paragraph -->\n<p><em><a href="'
        f'https://www.linkedin.com/feed/update/{post.urn}/">Originally posted on LinkedIn</a></em></p>\n'
        "<!-- /wp:paragraph -->"
    )
    title = post_title(paragraphs)
    return title, "\n\n".join(blocks), attachments[0].id if attachments else None


def image_extension(header: bytes) -> str:
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "webp"
    if header[4:12] in (b"ftypavif", b"ftypavis"):
        return "avif"
    raise ValueError("Unsupported image signature")
