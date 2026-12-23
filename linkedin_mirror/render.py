import json
import re
from dataclasses import dataclass
from html import unescape
from urllib.parse import parse_qsl, urlencode, urlsplit

from .links import link_resolver, linkify
from .model import ORGANIZATION_URN, Post
from .text import (
    URL_PATTERN,
    Mention,
    html_inline,
    html_url,
    parse_little,
    split_commentary,
)

PLAIN_PARAGRAPH = re.compile(r"<!-- wp:paragraph -->\n<p>(.*?)</p>\n<!-- /wp:paragraph -->", re.DOTALL)
EMBED_ATTRIBUTES = re.compile(r"<!-- wp:embed (\{.*?\}) -->", re.DOTALL)
HTML_LINK = re.compile(r'<a href="([^"]+)">[^<]*</a>')
LINE_END = re.compile(r"\s*(?:[.,!?;:]\s*)?(?=<br\s*/?>|$)")
BOUNDARY_BREAKS = re.compile(r"^(?:\s|<br\s*/?>)+|(?:\s|<br\s*/?>)+$", re.I)
TITLE_LIMIT = 100
RESHARE_PREFIX = "Reshare: "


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
    url = html_url(attachment.url)
    return (
        f'<!-- wp:image {{"id":{attachment.id},"sizeSlug":"full","linkDestination":"media"}} -->\n'
        f'<figure class="wp-block-image size-full"><a href="{url}"><img src="{url}" '
        f'alt="{html_inline(alt)}" class="wp-image-{attachment.id}"/></a></figure>\n<!-- /wp:image -->'
    )


def post_title(paragraphs: list[str], prefix: str = "") -> str:
    if not paragraphs:
        title = "LinkedIn post"
    else:
        lines = [line.strip() for line in parse_little(paragraphs[0]).split("\n") if line.strip()]
        if not lines:
            title = "LinkedIn post"
        else:
            title = lines[0]
            # A short opening such as "Come Join US!" is sometimes followed by the
            # actual heading on the next line of the same paragraph.
            if len(title.split()) <= 3 and len(lines) > 1 and len(lines[1]) >= 20 and not URL_PATTERN.match(lines[1]):
                title += " – " + lines[1]
    limit = TITLE_LIMIT - len(prefix)
    if len(title) > limit:
        title = title[:limit].rsplit(" ", 1)[0].rstrip() + "…"
    return prefix + title


def linkedin_post_url(urn: str) -> str:
    return f"https://www.linkedin.com/feed/update/{urn}/"


def reshare_note(urn: str) -> str:
    return (
        f'Reshare: see <a href="{linkedin_post_url(urn)}">the shared post on LinkedIn</a>. '
        'Remove this line and "Reshare:" in the title before publishing.'
    )


def render_post(
    post: Post, attachments: list[Attachment], resolver=None, *, omit_trailing_people=True
) -> tuple[str, str, int | None]:
    if [image.urn for image in post.images] != [attachment.urn for attachment in attachments]:
        raise ValueError("Imported images are incomplete or out of order")
    paragraphs, tokens = split_commentary(post.commentary, omit_trailing_people=omit_trailing_people)
    resolver = resolver or link_resolver()
    blocks = []
    if post.is_reshare:
        blocks.append(paragraph_block(reshare_note(post.urn)))
    for paragraph in tokens:
        html = render_tokens(paragraph, resolver)
        blocks.append(embed_youtube_links(paragraph_block(html)))
    blocks.extend(image_block(attachment, ref.alt) for ref, attachment in zip(post.images, attachments, strict=True))
    blocks.append(
        '<!-- wp:paragraph -->\n<p><em><a href="'
        f'{linkedin_post_url(post.urn)}">Originally posted on LinkedIn</a></em></p>\n'
        "<!-- /wp:paragraph -->"
    )
    title = post_title(paragraphs, RESHARE_PREFIX if post.is_reshare else "")
    return title, "\n\n".join(blocks), attachments[0].id if attachments else None
