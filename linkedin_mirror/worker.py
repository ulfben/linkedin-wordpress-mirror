import json
import tempfile
from dataclasses import replace
from pathlib import Path

from .media import download_image
from .model import ImageRef, parse_post
from .transform import Attachment, render_post


def process_one(
    queue, wordpress, directory: Path, *, downloader=download_image, resolver=None, omit_trailing_people=True
) -> bool:
    claimed = queue.claim()
    if claimed is None:
        return False
    job, images = claimed
    urn = job["urn"]
    download_position = None
    try:
        # Step 3 must handle parse_post() returning None: an organisation or
        # reshare mismatch currently fails here instead of being recorded.
        post = parse_post(json.loads(job["payload"]), queue.organization)
        existing = wordpress.find_post(post)
        if existing:
            queue.finish(urn, existing)
            return True
        post = replace(  # type: ignore[type-var]
            post,
            images=tuple(
                ImageRef(ref.urn, ref.alt or row["alt_text"] or "")
                for ref, row in zip(post.images, images, strict=True)  # type: ignore[union-attr]
            ),
        )
        attachments = []
        with tempfile.TemporaryDirectory(dir=directory) as work:
            for image, row in zip(post.images, images, strict=True):  # type: ignore[union-attr]
                if row["attachment_id"]:
                    attachment = Attachment(image.urn, row["attachment_id"], row["attachment_url"])
                else:
                    attachment = wordpress.find_image(post, image, row["position"])
                    if attachment is None:
                        download_position = row["position"]
                        path, extension = downloader(row["url"], Path(work))
                        download_position = None
                        attachment = wordpress.import_image(post, image, row["position"], path, extension)
                    queue.record_attachment(urn, row["position"], attachment.id, attachment.url)
                attachments.append(attachment)
            title, content, featured = render_post(
                post,  # type: ignore[arg-type]
                attachments,
                resolver,
                omit_trailing_people=omit_trailing_people,
            )
            wp_id = wordpress.create_draft(post, title, content, featured)
            queue.finish(urn, wp_id)
        return True
    except Exception as exc:
        # Keep the source manifest and completed attachment records for a safe retry.
        # Avoid persisting signed URLs or arbitrary remote response text in error messages.
        queue.fail(urn, type(exc).__name__, download_position)
        print(f"Import of {urn} failed: {type(exc).__name__}", flush=True)
        return True
