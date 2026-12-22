import re
from dataclasses import dataclass
from datetime import UTC, datetime

POST_URN = re.compile(r"urn:li:(?:share|ugcPost):[0-9]+\Z")
IMAGE_URN = re.compile(r"urn:li:image:[A-Za-z0-9_-]+\Z")
ORGANIZATION_URN = re.compile(r"urn:li:organization:[0-9]+\Z")


@dataclass(frozen=True)
class ImageRef:
    urn: str
    alt: str = ""


@dataclass(frozen=True)
class Post:
    urn: str
    commentary: str
    published_at: datetime
    images: tuple[ImageRef, ...]

    @property
    def slug(self) -> str:
        """The old identifier-based slug, retained for duplicate lookup."""
        return self.urn.lower().replace("urn:li:", "linkedin-", 1).replace(":", "-")


def parse_post(raw: dict, organization: str) -> Post | None:
    """Return a public original organization post, or skip a reshare/other author."""
    if not isinstance(raw, dict):
        raise ValueError("LinkedIn post must be an object")
    urn = raw.get("id", "")
    if not isinstance(urn, str) or not POST_URN.fullmatch(urn):
        raise ValueError("Invalid LinkedIn post URN")
    if raw.get("author") != organization or raw.get("reshareContext") is not None:
        return None
    if raw.get("visibility") != "PUBLIC" or raw.get("lifecycleState") != "PUBLISHED":
        return None
    published = raw.get("publishedAt")
    if not isinstance(published, (int, float)) or isinstance(published, bool):
        raise ValueError("LinkedIn post is missing its publication date")
    commentary = raw.get("commentary", "")
    if not isinstance(commentary, str):
        raise ValueError("LinkedIn commentary must be text")
    content = raw.get("content") or {}
    if not isinstance(content, dict):
        raise ValueError("Invalid LinkedIn content metadata")
    media: list[object]
    if "multiImage" in content:
        multi = content.get("multiImage")
        if multi is None:
            media = []
        elif not isinstance(multi, dict):
            raise ValueError("Invalid LinkedIn multi-image metadata")
        else:
            raw_media = multi.get("images")
            if raw_media is None:
                media = []
            elif not isinstance(raw_media, list):
                raise ValueError("LinkedIn image list must be an array")
            else:
                media = raw_media
    else:
        media = [content.get("media")]
    images = []
    for item in media:
        if item is None:
            continue
        if not isinstance(item, dict):
            raise ValueError("Invalid LinkedIn media item")
        image_urn = item.get("id", "")
        if isinstance(image_urn, str) and IMAGE_URN.fullmatch(image_urn):
            alt = item.get("altText") or ""
            if not isinstance(alt, str):
                raise ValueError("Image alternative text must be text")
            images.append(ImageRef(image_urn, alt))
    try:
        date = datetime.fromtimestamp(published / 1000, tz=UTC)
    except (ValueError, OverflowError, OSError) as exc:
        raise ValueError("Invalid LinkedIn publication date") from exc
    return Post(urn, commentary, date, tuple(images))


def skip_reason(raw: object, organization: str) -> str:
    """Why a stored or fetched post is not eligible for the mirror."""
    if not isinstance(raw, dict):
        return "stored LinkedIn post payload is empty"
    if raw.get("author") != organization:
        return "post author is no longer the configured organization"
    if raw.get("reshareContext") is not None:
        return "post became a reshare"
    return "post is no longer public and published"
