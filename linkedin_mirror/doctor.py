"""Read-only checks an operator runs before the first import.

Every check here reads configuration, files and WordPress. None of them creates
a state directory, migrates a database or writes to WordPress, so a failing
``doctor`` never leaves a half-configured queue behind.
"""

import os
import sqlite3
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .model import ORGANIZATION_URN
from .queue import SCHEMA_VERSION
from .wordpress import WordPress, WordPressError

MINIMUM_TOKEN_LENGTH = 32


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class Report:
    checks: list[Check]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)


def run(config: dict[str, str], wordpress: WordPress) -> Report:
    """Return every check without changing anything."""
    checks = [
        _organization(config),
        _token(config),
        _state_directory(config),
        _queue_database(config),
        _wp_cli(config),
        _wordpress(config, wordpress),
    ]
    return Report(checks)


def _organization(config: dict[str, str]) -> Check:
    name = "organization URN"
    value = config.get("LINKEDIN_ORGANIZATION_URN", "")
    if not value:
        return Check(name, False, "Set LINKEDIN_ORGANIZATION_URN")
    if not ORGANIZATION_URN.fullmatch(value):
        return Check(name, False, "LINKEDIN_ORGANIZATION_URN must be an organization URN")
    return Check(name, True, value)


def _token(config: dict[str, str]) -> Check:
    name = "receiver token"
    value = config.get("MIRROR_TOKEN", "")
    if not value:
        return Check(name, False, "Set MIRROR_TOKEN")
    if len(value) < MINIMUM_TOKEN_LENGTH:
        return Check(name, False, f"MIRROR_TOKEN must be at least {MINIMUM_TOKEN_LENGTH} characters")
    return Check(name, True, f"configured ({len(value)} characters)")


def _state_directory(config: dict[str, str]) -> Check:
    name = "state directory"
    value = config.get("MIRROR_STATE_DIR", "")
    if not value:
        return Check(name, False, "Set MIRROR_STATE_DIR")
    path = Path(value)
    if not path.is_dir():
        return Check(name, False, f"{path} does not exist; create it, owned by the service user")
    if not os.access(path, os.W_OK | os.X_OK):
        return Check(name, False, f"{path} is not writable by this user")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        return Check(name, False, f"{path} must not be readable by group or others (found {mode:04o})")
    return Check(name, True, f"{path} ({mode:04o})")


def _queue_database(config: dict[str, str]) -> Check:
    name = "queue database"
    value = config.get("MIRROR_STATE_DIR", "")
    if not value:
        return Check(name, True, "no state directory configured; the queue is created on the first batch")
    path = Path(value) / "queue.sqlite3"
    if not path.exists():
        return Check(name, True, "not created yet; the queue is created on the first batch")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        return Check(name, False, f"{path} must not be readable by group or others (found {mode:04o})")
    try:
        version = _schema_version(path)
    except (sqlite3.Error, OSError) as exc:
        return Check(name, False, f"{path} is not a readable queue database: {exc}")
    if version > SCHEMA_VERSION:
        return Check(name, False, f"schema version {version} is newer than this code ({SCHEMA_VERSION})")
    if version < 1:
        return Check(name, True, f"schema version {version}; the queue upgrades it on the next start")
    if version < SCHEMA_VERSION:
        return Check(name, True, f"schema version {version}; it upgrades to {SCHEMA_VERSION} on the next start")
    return Check(name, True, f"schema version {version} ({mode:04o})")


def _schema_version(path: Path) -> int:
    uri = f"file:{quote(str(path))}?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version:
            return int(version)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return 0 if "jobs" not in tables else 1
    finally:
        db.close()


def _wp_cli(config: dict[str, str]) -> Check:
    name = "WP-CLI"
    program = config.get("WP_CLI", "wp")
    try:
        # The program is the operator's binary and arguments are a list.
        result = subprocess.run(  # nosec B603
            [program, "--info"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return Check(name, False, f"cannot run {program}: {exc}")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return Check(name, False, f"{program} --info failed" + (f": {detail[0]}" if detail else ""))
    return Check(name, True, program)


def _wordpress(config: dict[str, str], wordpress: WordPress) -> Check:
    name = "WordPress"
    path = config.get("WORDPRESS_PATH", "")
    if not path:
        return Check(name, False, "Set WORDPRESS_PATH")
    if not Path(path).is_dir():
        return Check(name, False, f"{path} does not exist")
    try:
        result = subprocess.run(  # nosec B603
            [wordpress.wp, f"--path={path}", "core", "is-installed"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return Check(name, False, f"cannot check {path}: {exc}")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return Check(name, False, f"{path} is not a working WordPress install" + (f": {detail[0]}" if detail else ""))
    try:
        facts = wordpress.doctor()
    except WordPressError as exc:
        return Check(name, False, str(exc))
    problems = _configuration_problems(config, facts)
    if problems:
        return Check(name, False, "; ".join(problems))
    return Check(name, True, _wordpress_summary(facts))


def _configured_id(config: dict[str, str], key: str, *, allow_zero: bool = False) -> tuple[int | None, str | None]:
    value = config.get(key, "").strip()
    if not value:
        return None, None
    if not value.isdigit() or int(value) < 0:
        return None, f"{key} must be a positive number"
    identifier = int(value)
    if identifier == 0:
        if allow_zero:
            return None, None
        return None, f"{key} must be a positive number"
    return identifier, None


def _configuration_problems(config: dict[str, str], facts: dict) -> list[str]:
    problems = []
    author, error = _configured_id(config, "WORDPRESS_AUTHOR_ID")
    if error:
        problems.append(error)
    elif author is None:
        problems.append("Set WORDPRESS_AUTHOR_ID")
    elif not facts.get("author"):
        problems.append(f"WordPress user {author} does not exist")
    for key, flag in (("WORDPRESS_CATEGORY_ID", "category"), ("WORDPRESS_TAG_ID", "tag")):
        identifier, error = _configured_id(config, key, allow_zero=True)
        if error:
            problems.append(error)
        elif identifier is not None and not facts.get(flag):
            problems.append(f"WordPress {flag} {identifier} does not exist")
    if not facts.get("uploads"):
        problems.append("the WordPress uploads directory is not writable")
    return problems


def _wordpress_summary(facts: dict) -> str:
    parts = []
    if facts.get("author"):
        parts.append(f"author {facts['author']}")
    if facts.get("category"):
        parts.append(f"category {facts['category']}")
    if facts.get("tag"):
        parts.append(f"tag {facts['tag']}")
    if not facts.get("uploads"):
        parts.append("uploads are not writable")
    return ", ".join(parts) or "nothing configured"
