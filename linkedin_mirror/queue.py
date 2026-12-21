import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from .media import valid_download_url
from .model import IMAGE_URN, parse_post

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported')),
    wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS images (
    post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
    position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
    attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
    PRIMARY KEY (post_urn, position)
);
CREATE INDEX IF NOT EXISTS images_urn ON images(urn);
"""


class Queue:
    def __init__(self, path: Path, organization: str):
        self.path = path
        self.organization = organization
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _refresh(self, db, now: int):
        # A completed upload no longer needs a signed CDN download URL.
        db.execute(
            "UPDATE images SET url=NULL, expires=NULL WHERE expires <= ? OR attachment_id IS NOT NULL", (now + 30,)
        )
        db.execute("""
            UPDATE jobs SET state=CASE WHEN EXISTS (
                SELECT 1 FROM images WHERE post_urn=jobs.urn AND attachment_id IS NULL AND url IS NULL
            ) THEN 'pending' ELSE 'ready' END
            WHERE state IN ('pending','ready')
        """)

    def prepare(self, response: dict) -> dict:
        requested = None
        if isinstance(response, dict) and "response" in response:
            requested = response.get("requested_ids")
            if not isinstance(requested, list) or not all(isinstance(urn, str) for urn in requested):
                raise ValueError("Missing requested LinkedIn post IDs")
            response = response["response"]
        if not isinstance(response, dict) or not isinstance(response.get("results"), dict):
            raise ValueError("Expected a LinkedIn batch posts response with results")
        if requested is not None and set(requested) != set(response["results"]):
            raise ValueError("LinkedIn batch post results do not match the requested IDs; replay the acquisition")
        if response.get("errors") or any(str(status) != "200" for status in (response.get("statuses") or {}).values()):
            raise ValueError("LinkedIn batch post lookup was incomplete; replay the acquisition")

        posts = []
        skipped = 0
        for urn, raw in response["results"].items():
            post = parse_post(raw, self.organization)
            if raw.get("id") != urn:
                raise ValueError("LinkedIn result key does not match post ID")
            if post is None:
                skipped += 1
            else:
                posts.append((post, raw))

        now = int(time.time())
        inserted = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for post, raw in posts:
                cursor = db.execute(
                    "INSERT OR IGNORE INTO jobs (urn,payload,published_ms,state) VALUES (?,?,?,?)",
                    (
                        post.urn,
                        json.dumps(raw, ensure_ascii=False),
                        int(post.published_at.timestamp() * 1000),
                        "pending",
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                    db.executemany(
                        "INSERT INTO images (post_urn,position,urn) VALUES (?,?,?)",
                        [(post.urn, i, image.urn) for i, image in enumerate(post.images, 1)],
                    )
            self._refresh(db, now)
            missing = db.execute("""
                SELECT DISTINCT images.urn FROM images JOIN jobs ON jobs.urn=images.post_urn
                WHERE attachment_id IS NULL AND url IS NULL AND jobs.state='pending'
                ORDER BY images.urn LIMIT 200
            """).fetchall()
        ids = [row["urn"] for row in missing]
        batches = [
            {"ids_query": "List(" + ",".join(quote(urn, safe="") for urn in ids[i : i + 20]) + ")"}
            for i in range(0, len(ids), 20)
        ]
        return {"accepted": inserted, "duplicates": len(posts) - inserted, "skipped": skipped, "image_batches": batches}

    def supply_images(self, response: dict) -> dict:
        if not isinstance(response, dict) or not isinstance(response.get("results"), dict):
            raise ValueError("Expected a LinkedIn batch images response with results")
        now = int(time.time())
        supplied = 0
        rejected = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for urn, image in response["results"].items():
                if not IMAGE_URN.fullmatch(urn) or not isinstance(image, dict) or image.get("id") != urn:
                    raise ValueError("Invalid image result or mismatched image URN")
                url = image.get("downloadUrl")
                expires = image.get("downloadUrlExpiresAt")
                expires = int(expires / 1000) if isinstance(expires, (int, float)) else now + 600
                if (
                    image.get("status") != "AVAILABLE"
                    or not isinstance(url, str)
                    or not valid_download_url(url)
                    or expires <= now + 30
                ):
                    rejected += 1
                    continue
                alt = image.get("altText")
                cursor = db.execute(
                    """
                    UPDATE images SET url=?, expires=?, alt_text=?
                    WHERE urn=? AND attachment_id IS NULL AND post_urn IN (
                        SELECT urn FROM jobs WHERE state IN ('pending','ready')
                    )
                """,
                    (url, expires, alt if isinstance(alt, str) else None, urn),
                )
                supplied += cursor.rowcount
            self._refresh(db, now)
        return {"supplied_references": supplied, "unavailable_images": rejected + len(response.get("errors") or {})}

    def claim(self):
        now = int(time.time())
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._refresh(db, now)
            job = db.execute(
                "SELECT * FROM jobs WHERE state='ready' AND retry_at<=? ORDER BY published_ms,urn LIMIT 1", (now,)
            ).fetchone()
            if job is None:
                return None
            db.execute("UPDATE jobs SET state='processing' WHERE urn=?", (job["urn"],))
            images = db.execute("SELECT * FROM images WHERE post_urn=? ORDER BY position", (job["urn"],)).fetchall()
            return dict(job), [dict(row) for row in images]

    def record_attachment(self, post_urn: str, position: int, attachment_id: int, url: str):
        with self.connect() as db:
            db.execute(
                "UPDATE images SET attachment_id=?, attachment_url=?, url=NULL, expires=NULL "
                "WHERE post_urn=? AND position=?",
                (attachment_id, url, post_urn, position),
            )

    def finish(self, urn: str, wp_id: int):
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET state='imported', wp_id=?, payload=NULL, error=NULL, retry_at=0 WHERE urn=?",
                (wp_id, urn),
            )
            db.execute("DELETE FROM images WHERE post_urn=?", (urn,))

    def fail(self, urn: str, error: str, image_position: int | None = None):
        with self.connect() as db:
            if image_position is not None:
                db.execute(
                    "UPDATE images SET url=NULL, expires=NULL WHERE post_urn=? AND position=?", (urn, image_position)
                )
            db.execute(
                "UPDATE jobs SET state='pending', error=?, retry_at=? WHERE urn=?", (error, int(time.time()) + 60, urn)
            )
            self._refresh(db, int(time.time()))

    def recover(self):
        """Only call at worker startup after obtaining the exclusive worker lock."""
        with self.connect() as db:
            db.execute("UPDATE jobs SET state='pending' WHERE state='processing'")
            self._refresh(db, int(time.time()))

    def status(self) -> dict:
        with self.connect() as db:
            return dict(db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
