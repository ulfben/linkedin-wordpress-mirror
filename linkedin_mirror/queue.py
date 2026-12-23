import json
import math
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from .media import valid_download_url
from .model import IMAGE_URN, Post, parse_post, skip_reason
from .text import visible_text

SCHEMA_VERSION = 5
MAX_ATTEMPTS = 5
RETRY_BASE = 60
RETRY_CAP = 3600
RESHARE_MIN_CHARS = 200
SHORT_RESHARE_REASON = "reshare with under 200 characters of its own text"
IMAGE_URL_MIN_LIFETIME = 30
# LinkedIn's signed CDN URLs can stay valid for weeks; only reject absurd values.
IMAGE_URL_MAX_LIFETIME = 365 * 24 * 60 * 60
# Used when LinkedIn gives no expiry.
IMAGE_URL_DEFAULT_LIFETIME = 600


class ValidationError(ValueError):
    """A LinkedIn payload whose problem the receiver may tell the caller."""


@dataclass(frozen=True)
class ParsedBatch:
    posts: list[tuple[Post, dict]]
    skipped: list[dict]
    rejected: list[dict]
    not_found: list[str]


@dataclass(frozen=True)
class ImageSupply:
    urn: str
    url: str
    expires: int
    alt: str | None


@dataclass(frozen=True)
class ParsedImages:
    updates: list[ImageSupply]
    unavailable: list[tuple[str, object]]
    transient: list[tuple[str, object]]
    rejected: list[dict]
    unavailable_count: int
    error_count: int


def parse_batch(response: dict, organization: str) -> ParsedBatch:
    """Turn a LinkedIn posts response into valid posts and per-post rejections."""
    requested = None
    if isinstance(response, dict) and "response" in response:
        requested = response.get("requested_ids")
        if not isinstance(requested, list) or not all(isinstance(urn, str) for urn in requested):
            raise ValidationError("Missing requested LinkedIn post IDs")
        response = response["response"]
    if not isinstance(response, dict) or not isinstance(response.get("results"), dict):
        raise ValidationError("Expected a LinkedIn batch posts response with results")
    statuses = response.get("statuses") or {}
    errors = response.get("errors") or {}
    if not isinstance(statuses, dict) or not isinstance(errors, dict):
        raise ValidationError("Expected LinkedIn status and error maps")

    posts = []
    skipped = []
    rejected = []
    not_found = []
    rejected_ids = set()
    for urn, raw in response["results"].items():
        if requested is not None and urn not in requested:
            rejected.append({"id": urn, "reason": "LinkedIn returned an unrequested post"})
            rejected_ids.add(urn)
            continue
        error = errors.get(urn)
        error_status = error.get("status") if isinstance(error, dict) else None
        status = statuses.get(urn, error_status)
        if error is not None or (status is not None and str(status) != "200"):
            reason = f"LinkedIn reported status {status}" if status is not None else "LinkedIn lookup failed"
            rejected.append({"id": urn, "reason": reason})
            rejected_ids.add(urn)
            if str(status) == "404":
                not_found.append(urn)
            continue
        if not isinstance(raw, dict) or raw.get("id") != urn:
            rejected.append({"id": urn, "reason": "LinkedIn result key does not match post ID"})
            rejected_ids.add(urn)
            continue
        try:
            post = parse_post(raw, organization)
        except ValueError as exc:
            rejected.append({"id": urn, "reason": str(exc)})
            rejected_ids.add(urn)
            continue
        if post is None:
            skipped.append({"id": urn, "reason": skip_reason(raw, organization)})
        else:
            posts.append((post, raw))
    if requested is not None:
        for urn in requested:
            if urn in response["results"] or urn in rejected_ids:
                continue
            error = errors.get(urn)
            error_status = error.get("status") if isinstance(error, dict) else None
            status = statuses.get(urn, error_status)
            reason = "LinkedIn did not return this post"
            if status is not None:
                reason = f"LinkedIn reported status {status}"
            rejected.append({"id": urn, "reason": reason})
            rejected_ids.add(urn)
            if str(status) == "404":
                not_found.append(urn)
    for urn in errors:
        if urn not in response["results"] and urn not in rejected_ids:
            error = errors[urn]
            status = error.get("status") if isinstance(error, dict) else None
            reason = f"LinkedIn reported status {status}" if status is not None else "LinkedIn lookup failed"
            rejected.append({"id": urn, "reason": reason})
            if str(status) == "404":
                not_found.append(urn)
    return ParsedBatch(posts, skipped, rejected, not_found)


def transient_image_status(status: object) -> bool:
    """Return True when an image status asks us to retry later, not block."""
    if status is None:
        return True
    if isinstance(status, bool):
        return False
    if not isinstance(status, (int, float, str)):
        return False
    try:
        code = int(status)
    except (TypeError, ValueError):
        return False
    return code == 429 or 500 <= code <= 599


def parse_images(response: dict, now: int) -> ParsedImages:
    """Turn a LinkedIn images response into valid download URLs and rejections."""
    if not isinstance(response, dict) or not isinstance(response.get("results"), dict):
        raise ValidationError("Expected a LinkedIn batch images response with results")
    updates = []
    unavailable: list[tuple[str, object]] = []
    transient: list[tuple[str, object]] = []
    rejected = []
    unavailable_count = 0
    for urn, image in response["results"].items():
        if (
            not isinstance(urn, str)
            or not IMAGE_URN.fullmatch(urn)
            or not isinstance(image, dict)
            or image.get("id") != urn
        ):
            rejected.append({"id": str(urn), "reason": "Image result is invalid"})
            continue
        status = image.get("status")
        if status != "AVAILABLE":
            unavailable_count += 1
            rejected.append({"id": urn, "reason": f"LinkedIn reported status {status or 'UNKNOWN'}"})
            target = transient if transient_image_status(status) else unavailable
            target.append((urn, status))
            continue
        url = image.get("downloadUrl")
        expires = image_expiry(image.get("downloadUrlExpiresAt"), now)
        if not isinstance(url, str) or not valid_download_url(url) or expires is None:
            unavailable_count += 1
            rejected.append({"id": urn, "reason": "Image download URL is invalid or expired"})
            unavailable.append((urn, None))
            continue
        alt = image.get("altText")
        updates.append(ImageSupply(urn, url, expires, alt if isinstance(alt, str) else None))
    errors = response.get("errors") or {}
    if not isinstance(errors, dict):
        raise ValidationError("Expected a LinkedIn image error map")
    answered = set(response["results"])
    for urn, error in errors.items():
        if urn in answered:
            continue
        status = error.get("status") if isinstance(error, dict) else None
        reason = f"LinkedIn reported status {status}" if status is not None else "LinkedIn image lookup failed"
        rejected.append({"id": str(urn), "reason": reason})
        if isinstance(urn, str) and IMAGE_URN.fullmatch(urn):
            # An image answered only in the error map is as unavailable as a
            # non-AVAILABLE result. Transient statuses defer instead of blocking.
            target = transient if transient_image_status(status) else unavailable
            target.append((urn, status))
    return ParsedImages(updates, unavailable, transient, rejected, unavailable_count, len(errors))


def image_expiry(value: object, now: int) -> int | None:
    """Convert LinkedIn's millisecond expiry to seconds, or reject it."""
    if value is None:
        return now + IMAGE_URL_DEFAULT_LIFETIME
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    expires = int(value) // 1000
    if not now + IMAGE_URL_MIN_LIFETIME < expires <= now + IMAGE_URL_MAX_LIFETIME:
        return None
    return expires


def _table_columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def _infer_version(db: sqlite3.Connection) -> int:
    """Read the schema version of a database that predates user_version."""
    tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "jobs" not in tables:
        return 0
    if "attempts" not in _table_columns(db, "jobs"):
        return 1
    jobs_sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone()[0] or ""
    if "'blocked'" not in jobs_sql:
        return 2
    if "seen_posts" not in tables:
        return 3
    if "requests" not in tables:
        return 4
    return 5


def _v1_initial(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported')),
            wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS images (
            post_urn TEXT NOT NULL REFERENCES jobs(urn) ON DELETE CASCADE,
            position INTEGER NOT NULL, urn TEXT NOT NULL, url TEXT, expires INTEGER,
            attachment_id INTEGER, attachment_url TEXT, alt_text TEXT,
            PRIMARY KEY (post_urn, position)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS images_urn ON images(urn)")


def _v2_attempts(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE jobs_v2 (
            urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported','failed')),
            wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        INSERT INTO jobs_v2 (urn,payload,published_ms,state,wp_id,error,retry_at,attempts)
        SELECT urn,payload,published_ms,state,wp_id,error,retry_at,0 FROM jobs
    """)
    db.execute("DROP TABLE jobs")
    db.execute("ALTER TABLE jobs_v2 RENAME TO jobs")
    if "unavailable_attempts" not in _table_columns(db, "images"):
        db.execute("ALTER TABLE images ADD COLUMN unavailable_attempts INTEGER NOT NULL DEFAULT 0")


def _v3_blocked(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE jobs_v3 (
            urn TEXT PRIMARY KEY, payload TEXT, published_ms INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','ready','processing','imported','failed','blocked')),
            wp_id INTEGER, error TEXT, retry_at INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        INSERT INTO jobs_v3 (urn,payload,published_ms,state,wp_id,error,retry_at,attempts)
        SELECT urn,payload,published_ms,state,wp_id,error,retry_at,attempts FROM jobs
    """)
    db.execute("DROP TABLE jobs")
    db.execute("ALTER TABLE jobs_v3 RENAME TO jobs")
    if "unavailable_attempts" not in _table_columns(db, "images"):
        db.execute("ALTER TABLE images ADD COLUMN unavailable_attempts INTEGER NOT NULL DEFAULT 0")


def _v4_seen_posts(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS seen_posts (
            urn TEXT PRIMARY KEY,
            outcome TEXT NOT NULL CHECK (outcome IN ('rejected','skipped')),
            reason TEXT NOT NULL,
            first_seen INTEGER NOT NULL,
            last_seen INTEGER NOT NULL,
            seen INTEGER NOT NULL DEFAULT 1
        )
    """)


def _v5_requests(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS requests (
            urn TEXT PRIMARY KEY,
            requested_at INTEGER NOT NULL
        )
    """)


MIGRATIONS = [
    (1, _v1_initial),
    (2, _v2_attempts),
    (3, _v3_blocked),
    (4, _v4_seen_posts),
    (5, _v5_requests),
]


def _migrate(db: sqlite3.Connection) -> None:
    """Bring the database to the current schema under one write lock.

    Reading the version and running every migration in the same
    ``BEGIN IMMEDIATE`` transaction means two processes opening an old queue
    at the same time cannot both start from the same old version: the second
    waits for the lock, then sees the version the first wrote.
    """
    # Foreign keys are a connection setting, not a transactional one, so turn
    # them off before BEGIN; otherwise the jobs table rebuild would cascade
    # into images. Restore the connection's normal setting afterwards.
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                version = _infer_version(db)
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"Queue schema version {version} is newer than this code ({SCHEMA_VERSION})")
            for target, migration in MIGRATIONS:
                if target > version:
                    migration(db)
                    db.execute(f"PRAGMA user_version={target}")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        else:
            db.execute("COMMIT")
    finally:
        db.execute("PRAGMA foreign_keys=ON")


class Queue:
    def __init__(self, path: Path, organization: str):
        self.path = path
        self.organization = organization
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.parent.chmod(0o700)
        with self.connect() as db:
            path.chmod(0o600)
            _migrate(db)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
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

    def job(self, urn: str) -> dict | None:
        """Return one queued job, or None when the queue does not know it."""
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE urn=?", (urn,)).fetchone()
            return dict(row) if row else None

    def is_requested(self, urn: str) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM requests WHERE urn=?", (urn,)).fetchone() is not None

    def request(self, urn: str) -> bool:
        """Record a fetch request; return False when it was already open."""
        with self.connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO requests (urn,requested_at) VALUES (?,?)", (urn, int(time.time()))
            )
            return bool(cursor.rowcount)

    def prepare(self, response: dict) -> dict:
        batch = parse_batch(response, self.organization)
        now = int(time.time())
        not_found = set(batch.not_found)
        inserted = 0
        short_reshares = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Only the operator's own requests count here. Every scenario sends
            # requested_ids, so that list must never reopen a finished import.
            requested = {row["urn"] for row in db.execute("SELECT urn FROM requests").fetchall()}
            for post, raw in batch.posts:
                old = db.execute("SELECT state FROM jobs WHERE urn=?", (post.urn,)).fetchone()
                if (
                    post.is_reshare
                    and len(visible_text(post.commentary)) < RESHARE_MIN_CHARS
                    and post.urn not in requested
                    and old is None
                ):
                    short_reshares.append({"id": post.urn, "reason": SHORT_RESHARE_REASON})
                    continue
                if post.urn in requested and old is not None and old["state"] == "imported":
                    # A requested URN is being fetched again. Replace the old
                    # imported job and its image manifest as one unit.
                    db.execute("DELETE FROM images WHERE post_urn=?", (post.urn,))
                    db.execute("DELETE FROM jobs WHERE urn=?", (post.urn,))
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
                db.execute("DELETE FROM seen_posts WHERE urn=?", (post.urn,))
                if post.urn in requested:
                    db.execute("DELETE FROM requests WHERE urn=?", (post.urn,))
            # A requested post LinkedIn reports as missing is an outcome the
            # operator asked for, unlike an unsolicited 404 in a routine batch.
            self._record_seen(
                db,
                "rejected",
                (
                    {"id": row["id"], "reason": "LinkedIn reports the requested post no longer exists"}
                    for row in batch.rejected
                    if row["id"] in not_found and row["id"] in requested
                ),
                now,
            )
            self._record_seen(db, "rejected", (row for row in batch.rejected if row["id"] not in not_found), now)
            skipped = [*batch.skipped, *short_reshares]
            self._record_seen(db, "skipped", skipped, now)
            for urn in requested.intersection(not_found):
                db.execute("DELETE FROM requests WHERE urn=?", (urn,))
            for entry in skipped:
                if entry["id"] in requested:
                    db.execute("DELETE FROM requests WHERE urn=?", (entry["id"],))
            self._refresh(db, now)
            missing = db.execute("""
                SELECT DISTINCT images.urn FROM images JOIN jobs ON jobs.urn=images.post_urn
                WHERE attachment_id IS NULL AND url IS NULL AND jobs.state='pending'
                ORDER BY images.urn LIMIT 200
            """).fetchall()
            requested_rows = db.execute("SELECT urn FROM requests ORDER BY requested_at,urn LIMIT 200").fetchall()
        ids = [row["urn"] for row in missing]
        batches = [
            {"ids_query": "List(" + ",".join(quote(urn, safe="") for urn in ids[i : i + 20]) + ")"}
            for i in range(0, len(ids), 20)
        ]
        request_ids = [row["urn"] for row in requested_rows]
        post_batches = [
            {
                "ids_query": "List(" + ",".join(quote(urn, safe="") for urn in request_ids[i : i + 20]) + ")",
                "ids": request_ids[i : i + 20],
            }
            for i in range(0, len(request_ids), 20)
        ]
        return {
            "accepted": inserted,
            "duplicates": len(batch.posts) - inserted - len(short_reshares),
            "skipped": len(skipped),
            "rejected": batch.rejected,
            "not_found": batch.not_found,
            "image_batches": batches,
            "post_batches": post_batches,
        }

    @staticmethod
    def _record_seen(db: sqlite3.Connection, outcome: str, entries, now: int) -> None:
        db.executemany(
            """
            INSERT INTO seen_posts (urn,outcome,reason,first_seen,last_seen,seen)
            VALUES (?,?,?,?,?,1)
            ON CONFLICT(urn) DO UPDATE SET
                outcome=excluded.outcome, reason=excluded.reason,
                last_seen=excluded.last_seen, seen=seen+1
            """,
            [(entry["id"], outcome, entry["reason"], now, now) for entry in entries],
        )

    def supply_images(self, response: dict) -> dict:
        now = int(time.time())
        parsed = parse_images(response, now)
        supplied = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for update in parsed.updates:
                cursor = db.execute(
                    """
                    UPDATE images SET url=?, expires=?, alt_text=?, unavailable_attempts=0
                    WHERE urn=? AND attachment_id IS NULL AND post_urn IN (
                        SELECT urn FROM jobs WHERE state IN ('pending','ready')
                    )
                """,
                    (update.url, update.expires, update.alt, update.urn),
                )
                supplied += cursor.rowcount
            for urn, status in parsed.unavailable:
                self._count_unavailable_image(db, urn, status)
            for urn, status in parsed.transient:
                self._defer_for_transient_image(db, urn, status, now)
            self._refresh(db, now)
            self._clear_image_deferrals(db)
        return {
            "supplied_references": supplied,
            "unavailable_images": parsed.unavailable_count + parsed.error_count,
            "rejected": parsed.rejected,
        }

    # Matches the error written by _defer_for_transient_image. A job's own import
    # failure never matches, so its error and backoff are left alone.
    IMAGE_DEFERRAL = "image: % is temporarily unavailable (LinkedIn status %"

    @staticmethod
    def _defer_for_transient_image(db: sqlite3.Connection, urn: str, status: object, now: int):
        reason = (
            f"image: {urn} is temporarily unavailable (LinkedIn status {status if status is not None else 'UNKNOWN'})"
        )
        db.execute(
            """
            UPDATE jobs SET
                error=CASE WHEN error IS NULL OR error LIKE ? THEN ? ELSE error END,
                retry_at=MAX(retry_at, ?)
            WHERE state IN ('pending','ready') AND urn IN (
                SELECT post_urn FROM images
                WHERE urn=? AND attachment_id IS NULL AND url IS NULL
            )
        """,
            (Queue.IMAGE_DEFERRAL, reason, now + RETRY_BASE, urn),
        )

    @staticmethod
    def _clear_image_deferrals(db: sqlite3.Connection):
        db.execute(
            """
            UPDATE jobs SET error=NULL, retry_at=0
            WHERE state='ready' AND error LIKE ? AND NOT EXISTS (
                SELECT 1 FROM images
                WHERE post_urn=jobs.urn AND attachment_id IS NULL AND url IS NULL
            )
        """,
            (Queue.IMAGE_DEFERRAL,),
        )

    @staticmethod
    def _count_unavailable_image(db: sqlite3.Connection, urn: str, status: object):
        db.execute(
            """
            UPDATE images SET unavailable_attempts=unavailable_attempts+1
            WHERE urn=? AND post_urn IN (SELECT urn FROM jobs WHERE state IN ('pending','ready'))
        """,
            (urn,),
        )
        rows = db.execute(
            "SELECT DISTINCT post_urn FROM images WHERE urn=? AND unavailable_attempts>=3", (urn,)
        ).fetchall()
        reason = f"block image: {urn} is unavailable (LinkedIn status {status or 'UNKNOWN'})"
        for row in rows:
            db.execute(
                """
                UPDATE jobs SET state='blocked', error=?, retry_at=0
                WHERE urn=? AND state IN ('pending','ready')
            """,
                (reason, row["post_urn"]),
            )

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

    def fail(self, urn: str, error: str, image_position: int | None = None, *, final: bool = False):
        now = int(time.time())
        with self.connect() as db:
            if image_position is not None:
                # The image must be fetched and imported again, so a recorded
                # attachment for it is no longer trusted either.
                db.execute(
                    "UPDATE images SET attachment_id=NULL, attachment_url=NULL, url=NULL, expires=NULL "
                    "WHERE post_urn=? AND position=?",
                    (urn, image_position),
                )
            row = db.execute("SELECT attempts FROM jobs WHERE urn=?", (urn,)).fetchone()
            if row is None:
                return
            attempts = row["attempts"] + 1
            if final or attempts >= MAX_ATTEMPTS:
                state, retry_at = "failed", 0
            else:
                state, retry_at = "pending", now + min(RETRY_BASE * 2 ** (attempts - 1), RETRY_CAP)
            db.execute(
                "UPDATE jobs SET state=?, attempts=?, error=?, retry_at=? WHERE urn=?",
                (state, attempts, error, retry_at, urn),
            )
            self._refresh(db, now)

    def retry(self, urn: str | None = None, all: bool = False) -> int:
        if urn is None and not all:
            raise ValueError("Choose a job URN or --all")
        now = int(time.time())
        with self.connect() as db:
            if all:
                rows = db.execute("SELECT urn FROM jobs WHERE state IN ('failed','blocked') ORDER BY urn").fetchall()
            else:
                rows = db.execute(
                    "SELECT urn FROM jobs WHERE urn=? AND state IN ('failed','blocked')", (urn,)
                ).fetchall()
            urns = [row["urn"] for row in rows]
            if not urns:
                if all:
                    return 0
                raise ValueError(f"No failed job with URN {urn}")
            db.executemany(
                "UPDATE jobs SET state='pending', attempts=0, error=NULL, retry_at=0 WHERE urn=?",
                [(item,) for item in urns],
            )
            db.executemany("UPDATE images SET unavailable_attempts=0 WHERE post_urn=?", [(item,) for item in urns])
            self._refresh(db, now)
            return len(urns)

    def recover(self):
        """Only call at worker startup after obtaining the exclusive worker lock."""
        with self.connect() as db:
            db.execute("UPDATE jobs SET state='pending' WHERE state='processing'")
            self._refresh(db, int(time.time()))

    def status(self) -> dict:
        with self.connect() as db:
            counts = dict(db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
            waiting: dict[str, list[str]] = {}
            for row in db.execute(
                "SELECT post_urn, urn FROM images "
                "WHERE attachment_id IS NULL AND url IS NULL ORDER BY post_urn, position"
            ).fetchall():
                waiting.setdefault(row["post_urn"], []).append(row["urn"])
            pending = []
            for row in db.execute(
                "SELECT urn, state, attempts, error, retry_at FROM jobs WHERE state IN ('pending','ready') ORDER BY urn"
            ).fetchall():
                retry_at = row["retry_at"]
                pending.append(
                    {
                        "urn": row["urn"],
                        "state": row["state"],
                        "attempts": row["attempts"],
                        "error": row["error"],
                        "retry_at": datetime.fromtimestamp(retry_at, UTC).isoformat() if retry_at else None,
                        "waiting_images": waiting.get(row["urn"], []),
                    }
                )
            failed = [
                dict(row)
                for row in db.execute(
                    "SELECT urn, attempts, error FROM jobs WHERE state='failed' ORDER BY urn"
                ).fetchall()
            ]
            blocked = [
                dict(row)
                for row in db.execute(
                    "SELECT urn, attempts, error FROM jobs WHERE state='blocked' ORDER BY urn"
                ).fetchall()
            ]
            rejected = [
                dict(row)
                for row in db.execute(
                    "SELECT urn, reason, seen FROM seen_posts WHERE outcome='rejected' ORDER BY urn"
                ).fetchall()
            ]
            requests = [
                {
                    "urn": row["urn"],
                    "requested_at": datetime.fromtimestamp(row["requested_at"], UTC).isoformat(),
                }
                for row in db.execute("SELECT urn, requested_at FROM requests ORDER BY requested_at,urn").fetchall()
            ]
            return {
                "counts": counts,
                "pending": pending,
                "failed": failed,
                "blocked": blocked,
                "rejected": rejected,
                "requests": requests,
            }

    def report(self) -> dict:
        """Count every post the mirror has seen, by what became of it.

        A post is seen once it is either accepted into `jobs` or recorded in
        `seen_posts` (rejected by LinkedIn or skipped as ineligible). Posts
        LinkedIn reported as missing are not seen: nothing says they exist.
        A post with a job is counted by its job alone, even if LinkedIn later
        rejected it or it became ineligible, so the counts add up to the total.
        """
        with self.connect() as db:
            total = db.execute(
                "SELECT COUNT(*) FROM (SELECT urn FROM jobs UNION SELECT urn FROM seen_posts)"
            ).fetchone()[0]
            jobs = dict(db.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
            outcomes = dict(
                db.execute(
                    """
                    SELECT outcome, COUNT(*) FROM seen_posts
                    WHERE urn NOT IN (SELECT urn FROM jobs) GROUP BY outcome
                    """
                ).fetchall()
            )
            reasons = [
                dict(row)
                for row in db.execute(
                    """
                    SELECT outcome, reason, COUNT(*) AS count FROM seen_posts
                    WHERE urn NOT IN (SELECT urn FROM jobs)
                    GROUP BY outcome, reason ORDER BY outcome, count DESC, reason
                    """
                ).fetchall()
            ]
            skipped_reshares = [
                {
                    "urn": row["urn"],
                    "reason": row["reason"],
                    "first_seen": datetime.fromtimestamp(row["first_seen"], UTC).isoformat(),
                    "last_seen": datetime.fromtimestamp(row["last_seen"], UTC).isoformat(),
                }
                for row in db.execute(
                    """
                    SELECT urn, reason, first_seen, last_seen FROM seen_posts
                    WHERE outcome='skipped'
                      AND reason IN (?, 'post became a reshare')
                      AND urn NOT IN (SELECT urn FROM jobs)
                    ORDER BY last_seen DESC, urn
                    """,
                    (SHORT_RESHARE_REASON,),
                ).fetchall()
            ]
        return {
            "total": total,
            "imported": jobs.get("imported", 0),
            "failed": jobs.get("failed", 0),
            "blocked": jobs.get("blocked", 0),
            "pending": jobs.get("pending", 0) + jobs.get("ready", 0),
            "processing": jobs.get("processing", 0),
            "rejected": outcomes.get("rejected", 0),
            "skipped": outcomes.get("skipped", 0),
            "reasons": reasons,
            "skipped_reshares": skipped_reshares,
        }
