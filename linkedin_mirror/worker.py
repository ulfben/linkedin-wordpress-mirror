import json
import re
import tempfile
from dataclasses import replace
from pathlib import Path

from .media import download_image
from .model import ImageRef, parse_post
from .transform import Attachment, render_post


class PermanentImportError(Exception):
    """A stored job that can never succeed on retry."""


def clean_message(value: object) -> str:
    """Keep an error readable without signed URLs or authorisation tokens."""
    text = " ".join(str(value).split())
    text = re.sub(r"(https?://\S+?)\?\S*", r"\1?<redacted>", text)
    text = re.sub(r"(?i)(bearer\s+)\S+", r"\1<redacted>", text)
    return text[:300]


def describe_error(operation: str, exc: Exception) -> str:
    message = clean_message(exc)
    detail = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return f"{operation}: {detail}"


def skip_reason(raw: object, organization: str) -> str:
    if not isinstance(raw, dict):
        return "stored LinkedIn post payload is empty"
    if raw.get("author") != organization:
        return "post author is no longer the configured organization"
    if raw.get("reshareContext") is not None:
        return "post became a reshare"
    return "post is no longer public and published"


def process_one(
    queue, wordpress, directory: Path, *, downloader=download_image, resolver=None, omit_trailing_people=True
) -> bool:
    claimed = queue.claim()
    if claimed is None:
        return False
    job, images = claimed
    urn = job["urn"]
    operation = "parse stored post"
    download_position = None
    try:
        try:
            raw = json.loads(job["payload"] or "null")
        except json.JSONDecodeError as exc:
            raise PermanentImportError(f"stored payload is not valid JSON: {exc}") from exc
        if raw is None:
            raise PermanentImportError("stored LinkedIn post payload is empty")
        post = parse_post(raw, queue.organization)
        if post is None:
            raise PermanentImportError(skip_reason(raw, queue.organization))
        operation = "find existing post"
        existing = wordpress.find_post(post)
        if existing:
            queue.finish(urn, existing)
            return True
        post = replace(
            post,
            images=tuple(
                ImageRef(ref.urn, ref.alt or row["alt_text"] or "")
                for ref, row in zip(post.images, images, strict=True)
            ),
        )
        attachments = []
        with tempfile.TemporaryDirectory(dir=directory) as work:
            for image, row in zip(post.images, images, strict=True):
                position = row["position"]
                if row["attachment_id"]:
                    attachment = Attachment(image.urn, row["attachment_id"], row["attachment_url"])
                else:
                    operation = f"find image {position}"
                    attachment = wordpress.find_image(post, image, position)
                    if attachment is None:
                        operation = f"download image {position}"
                        download_position = position
                        path, extension = downloader(row["url"], Path(work))
                        download_position = None
                        operation = f"import image {position}"
                        attachment = wordpress.import_image(post, image, position, path, extension)
                    queue.record_attachment(urn, position, attachment.id, attachment.url)
                attachments.append(attachment)
            operation = "render post"
            title, content, featured = render_post(
                post,
                attachments,
                resolver,
                omit_trailing_people=omit_trailing_people,
            )
            operation = "create draft"
            wp_id = wordpress.create_draft(post, title, content, featured)
            queue.finish(urn, wp_id)
        return True
    except PermanentImportError as exc:
        message = clean_message(exc)
        queue.fail(urn, f"parse stored post: {message}", download_position, final=True)
        print(f"Import of {urn} stopped: {message}", flush=True)
        return True
    except Exception as exc:
        # Keep the source manifest and completed attachment records for a safe retry.
        # Avoid persisting signed URLs or arbitrary remote response text in error messages.
        message = describe_error(operation, exc)
        queue.fail(urn, message, download_position)
        print(f"Import of {urn} failed: {message}", flush=True)
        return True
