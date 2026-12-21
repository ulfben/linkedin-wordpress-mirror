import json
import re
import tempfile
from dataclasses import replace
from pathlib import Path

from .media import download_image
from .model import ImageRef, parse_post
from .render import Attachment, render_post


class PermanentImportError(Exception):
    """A stored job that can never succeed on retry."""


class StageError(Exception):
    """A failure in one named import stage, with the image position if relevant."""

    def __init__(self, operation: str, cause: Exception, image_position: int | None = None):
        super().__init__(str(cause))
        self.operation = operation
        self.cause = cause
        self.image_position = image_position


def run_stage(operation: str, function, *args, image_position: int | None = None, **kwargs):
    try:
        return function(*args, **kwargs)
    except PermanentImportError:
        raise
    except Exception as exc:
        raise StageError(operation, exc, image_position) from exc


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


def stored_post(job: dict, organization: str):
    try:
        raw = json.loads(job["payload"] or "null")
    except json.JSONDecodeError as exc:
        raise PermanentImportError(f"stored payload is not valid JSON: {exc}") from exc
    if raw is None:
        raise PermanentImportError("stored LinkedIn post payload is empty")
    try:
        post = parse_post(raw, organization)
    except Exception as exc:
        raise StageError("parse stored post", exc) from exc
    if post is None:
        raise PermanentImportError(skip_reason(raw, organization))
    return post


def attach_images(queue, wordpress, post, images: list[dict], directory: Path, downloader):
    post = replace(
        post,
        images=tuple(
            ImageRef(ref.urn, ref.alt or row["alt_text"] or "") for ref, row in zip(post.images, images, strict=True)
        ),
    )
    attachments = []
    with tempfile.TemporaryDirectory(dir=directory) as work:
        for image, row in zip(post.images, images, strict=True):
            position = row["position"]
            if row["attachment_id"]:
                attachment = Attachment(image.urn, row["attachment_id"], row["attachment_url"])
            else:
                attachment = run_stage(f"find image {position}", wordpress.find_image, post, image, position)
                if attachment is None:
                    path, extension = run_stage(
                        f"download image {position}",
                        downloader,
                        row["url"],
                        Path(work),
                        image_position=position,
                    )
                    attachment = run_stage(
                        f"import image {position}", wordpress.import_image, post, image, position, path, extension
                    )
                    run_stage(
                        f"import image {position}",
                        queue.record_attachment,
                        post.urn,
                        position,
                        attachment.id,
                        attachment.url,
                    )
            attachments.append(attachment)
    return post, attachments


def process_one(
    queue, wordpress, directory: Path, *, downloader=download_image, resolver=None, omit_trailing_people=True
) -> bool:
    claimed = queue.claim()
    if claimed is None:
        return False
    job, images = claimed
    urn = job["urn"]
    try:
        post = stored_post(job, queue.organization)
        existing = run_stage("find existing post", wordpress.find_post, post)
        if existing:
            run_stage("find existing post", queue.finish, urn, existing)
            return True
        post, attachments = attach_images(queue, wordpress, post, images, directory, downloader)
        title, content, featured = run_stage(
            "render post",
            render_post,
            post,
            attachments,
            resolver,
            omit_trailing_people=omit_trailing_people,
        )
        wp_id = run_stage("create draft", wordpress.create_draft, post, title, content, featured)
        run_stage("create draft", queue.finish, urn, wp_id)
        return True
    except PermanentImportError as exc:
        message = clean_message(exc)
        queue.fail(urn, f"parse stored post: {message}", None, final=True)
        print(f"Import of {urn} stopped: {message}", flush=True)
        return True
    except StageError as exc:
        # Keep the source manifest and completed attachment records for a safe retry.
        # Avoid persisting signed URLs or arbitrary remote response text in error messages.
        message = describe_error(exc.operation, exc.cause)
        queue.fail(urn, message, exc.image_position)
        print(f"Import of {urn} failed: {message}", flush=True)
        return True
    except Exception as exc:
        # Anything outside a named stage (a full disk, a permission error, a
        # damaged queue row) is recorded too, so one job can't stop the worker
        # and come back first in line on every run.
        message = describe_error("import", exc)
        queue.fail(urn, message)
        print(f"Import of {urn} failed: {message}", flush=True)
        return True
