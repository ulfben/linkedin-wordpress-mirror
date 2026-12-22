"""Read-only comparison of the import queue with WordPress."""

from .queue import Queue
from .wordpress import WordPress

BATCH_SIZE = 100


def compare(queue: Queue, wordpress: WordPress) -> dict:
    """Return the four differences without changing either side."""
    with queue.connect() as db:
        jobs = [
            dict(row)
            for row in db.execute("SELECT urn, wp_id FROM jobs WHERE state='imported' ORDER BY urn").fetchall()
        ]
        known = {row["urn"] for row in db.execute("SELECT urn FROM jobs").fetchall()}
    known_ids = {int(job["wp_id"]) for job in jobs if job["wp_id"] is not None}

    posts_by_id: dict[int, dict] = {}
    with_ids = [job for job in jobs if job["wp_id"] is not None]
    for start in range(0, len(with_ids), BATCH_SIZE):
        batch = with_ids[start : start + BATCH_SIZE]
        posts_by_id.update(wordpress.post_states([int(job["wp_id"]) for job in batch]))

    sources_by_urn: dict[str, list[dict]] = {}
    without_ids = [job for job in jobs if job["wp_id"] is None]
    for start in range(0, len(without_ids), BATCH_SIZE):
        batch = without_ids[start : start + BATCH_SIZE]
        for found in wordpress.posts_for_sources([job["urn"] for job in batch]):
            sources_by_urn.setdefault(str(found.get("urn", "")), []).append(found)
            known_ids.add(int(found["id"]))

    missing: list[dict] = []
    in_trash: list[dict] = []
    reassigned: list[dict] = []
    for job in jobs:
        urn = job["urn"]
        wp_id = job["wp_id"]
        post: dict | None
        if wp_id is not None:
            post = posts_by_id.get(int(wp_id))
        else:
            matches = sources_by_urn.get(urn, [])
            post = None
            for match in matches:
                if match.get("status") != "trash":
                    post = match
                    break
            if post is None and matches:
                post = matches[0]
        if post is None:
            missing.append({"urn": urn, "wp_id": wp_id})
        elif post.get("status") == "trash":
            in_trash.append({"urn": urn, "wp_id": int(post["id"])})
        else:
            source = str(post.get("source") or "")
            if source and source != urn:
                reassigned.append({"urn": urn, "wp_id": int(post["id"]), "wordpress_source": source})

    unknown_imports = []
    after_id = 0
    while True:
        imports, next_id = wordpress.completed_imports(after_id, BATCH_SIZE)
        for item in imports:
            urn = str(item.get("urn", ""))
            # A queue row for the same WordPress ID may now carry another source
            # URN; that is reassigned above, not a wholly unknown import.
            if urn not in known and int(item["id"]) not in known_ids:
                unknown_imports.append({"urn": urn, "wp_id": int(item["id"])})
        if next_id is None:
            break
        after_id = int(next_id)

    return {
        "missing": missing,
        "in_trash": in_trash,
        "reassigned": reassigned,
        "unknown_imports": unknown_imports,
        "counts": {
            "missing": len(missing),
            "in_trash": len(in_trash),
            "reassigned": len(reassigned),
            "unknown_imports": len(unknown_imports),
        },
    }


def format_report(report: dict) -> str:
    sections = (
        (
            "missing",
            "Missing from WordPress",
            "Run `sudo linkedin-wordpress-mirror fetch <urn>` to bring a missing post back.",
        ),
        (
            "in_trash",
            "In the WordPress trash",
            "Run `sudo linkedin-wordpress-mirror fetch <urn>` if the post should come back for review.",
        ),
        (
            "reassigned",
            "WordPress ID now belongs to another source",
            "Inspect it in WordPress. Run `sudo linkedin-wordpress-mirror fetch <urn>` to bring the original back.",
        ),
        (
            "unknown_imports",
            "Finished imports the queue does not know",
            "This is normal after restoring an old queue backup. Leave them, or restore the backup that recorded them.",
        ),
    )
    lines = []
    for key, title, action in sections:
        entries = report[key]
        lines.append(f"{title}: {len(entries)}")
        for entry in entries:
            detail = f"  {entry['urn']}"
            if entry.get("wp_id") is None:
                detail += " (no WordPress ID)"
            else:
                detail += f" (WordPress ID {entry['wp_id']})"
            if entry.get("wordpress_source"):
                detail += f" is now {entry['wordpress_source']}"
            lines.append(detail)
        lines.append(f"  {action}")
        lines.append("")
    return "\n".join(lines).rstrip()
