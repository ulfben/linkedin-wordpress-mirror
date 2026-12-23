import re
from dataclasses import dataclass
from html import escape

RESERVED = r"[|{}@\[\]()<>#\\*_~]"
LITTLE = re.compile(
    rf"\\({RESERVED})|@(?:\[((?:\\.|[^\\\]])*)\]\s*)?\((urn:li:[^)]+)\)"
    r"|\{hashtag\|\\?([#＃])\|((?:\\.|[^\\}])*)\}"
)
URL_PATTERN = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
PARAGRAPH_BREAK = re.compile(r"\n(?:[^\S\n]*\n)+")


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


def split_commentary(
    commentary: str, *, omit_trailing_people: bool = True
) -> tuple[list[str], list[list[str | Mention]]]:
    """Split commentary into paragraphs and little-format tokens.

    With omit_trailing_people, drop trailing paragraphs that only tag people.
    """
    normalized = commentary.replace("\r\n", "\n").replace("\r", "\n")
    paragraphs = [paragraph for paragraph in PARAGRAPH_BREAK.split(normalized) if paragraph.strip()]
    tokens = [little_tokens(paragraph) for paragraph in paragraphs]
    if omit_trailing_people:
        while tokens and person_tag_list(tokens[-1]):
            tokens.pop()
            paragraphs.pop()
    return paragraphs, tokens


def visible_text(commentary: str) -> str:
    """The text a reader sees, without trailing paragraphs that only tag people."""
    paragraphs, _ = split_commentary(commentary, omit_trailing_people=True)
    return "\n\n".join(parse_little(paragraph).strip() for paragraph in paragraphs).strip()


def html_text(value: str) -> str:
    return escape(value, quote=True).replace("&#x27;", "&#39;")


def html_url(value: str) -> str:
    """An attribute value: brackets encoded so a URL cannot become a shortcode."""
    return html_text(value.replace("[", "%5B").replace("]", "%5D"))


def html_inline(value: str) -> str:
    """Text for HTML content: square brackets must not become a shortcode."""
    return html_text(value).replace("[", "&#91;").replace("]", "&#93;")
