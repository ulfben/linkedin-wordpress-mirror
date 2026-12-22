"""Record a request to fetch one LinkedIn post again."""

from dataclasses import dataclass

from .model import POST_URN
from .queue import Queue
from .wordpress import WordPress


@dataclass(frozen=True)
class FetchResult:
    ok: bool
    message: str


def fetch_post(queue: Queue, wordpress: WordPress, urn: str) -> FetchResult:
    """Apply the fetch rules, changing only the queue's request rows."""
    if not POST_URN.fullmatch(urn):
        raise ValueError("Not a LinkedIn post URN (expected urn:li:share or urn:li:ugcPost)")
    if queue.is_requested(urn):
        return FetchResult(True, f"{urn} is already requested; nothing changed.")

    job = queue.job(urn)
    if job is not None:
        state = job["state"]
        if state in ("pending", "ready", "processing"):
            return FetchResult(False, f"Cannot fetch {urn}: it is already queued ({state}).")
        if state in ("failed", "blocked"):
            return FetchResult(
                False,
                f"Cannot fetch {urn}: its job is {state}; run `sudo linkedin-wordpress-mirror retry {urn}` first.",
            )
        if state == "imported":
            wp_id = job["wp_id"]
            if wp_id is not None:
                post = wordpress.post_states([int(wp_id)]).get(int(wp_id))
            else:
                # A damaged or very old queue row can lack the WordPress ID.
                # Ask by source metadata rather than guessing that the post is gone.
                matches = wordpress.posts_for_sources([urn])
                post = (
                    next((match for match in matches if match.get("status") != "trash"), matches[0])
                    if matches
                    else None
                )
            if post is None:
                queue.request(urn)
                return FetchResult(True, f"Requested {urn}; its WordPress post is gone.")
            source = post.get("source")
            if source and source != urn:
                queue.request(urn)
                return FetchResult(True, f"Requested {urn}; its WordPress ID now belongs to another LinkedIn post.")
            status = post.get("status")
            if status == "trash":
                queue.request(urn)
                return FetchResult(True, f"Requested {urn}; its WordPress post is in the trash.")
            return FetchResult(
                False,
                f"Cannot fetch {urn}: it is already imported as WordPress post {post['id']} ({status}).",
            )
        raise ValueError(f"Unknown queue state {state!r} for {urn}")

    queue.request(urn)
    return FetchResult(True, f"Requested {urn}; the next fetch scenario run will collect it.")
