import argparse
import hmac
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from wsgiref.simple_server import make_server

from . import doctor
from .fetch import fetch_post
from .model import ORGANIZATION_URN
from .privileges import PrivilegeError, drop_privileges
from .queue import Queue, ValidationError
from .reconcile import compare, format_report
from .settings import SettingsError, load_settings
from .wordpress import WordPress, WordPressError
from .worker import process_one

logger = logging.getLogger(__name__)


class ConfigurationError(ValueError):
    """A missing or unusable setting the command can explain to its caller."""


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ConfigurationError(f"Set {name}. Run it with sudo, or set the variable in the environment.")
    return value


def configured_queue() -> Queue:
    organization = required("LINKEDIN_ORGANIZATION_URN")
    if not ORGANIZATION_URN.fullmatch(organization):
        raise ConfigurationError("LINKEDIN_ORGANIZATION_URN must be an organization URN")
    return Queue(Path(required("MIRROR_STATE_DIR")) / "queue.sqlite3", organization)


def print_report(report: dict) -> None:
    print(f"Seen posts: {report['total']}")
    for name in ("imported", "failed", "blocked", "pending", "processing", "rejected", "skipped"):
        print(f"  {name:<10} {report[name]}")
    for outcome, title in (("rejected", "Rejected reasons"), ("skipped", "Skipped reasons")):
        rows = [row for row in report["reasons"] if row["outcome"] == outcome]
        if rows:
            print(f"\n{title}:")
            for row in rows:
                print(f"  {row['count']:>3}  {row['reason']}")
    reshares = report["skipped_reshares"]
    if reshares:
        print("\nSkipped reshares:")
        for entry in reshares:
            link = f"https://www.linkedin.com/feed/update/{entry['urn']}/"
            print(f"  {entry['last_seen'][:10]}  {entry['urn']}  {link}")
        print("  To import one: sudo linkedin-wordpress-mirror fetch <urn>")


def build_app(queue: Queue, token: str):
    if len(token) < 32:
        raise ValueError("MIRROR_TOKEN must be a random secret of at least 32 characters")

    def app(environ, start_response):
        def respond(status, payload):
            data = json.dumps(payload).encode("utf-8")
            start_response(
                status,
                [
                    ("Content-Type", "application/json"),
                    ("Content-Length", str(len(data))),
                    ("Cache-Control", "no-store"),
                ],
            )
            return [data]

        supplied = environ.get("HTTP_AUTHORIZATION", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
            return respond("401 Unauthorized", {"error": "Unauthorized"})
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        if method == "GET" and path == "/status":
            return respond("200 OK", queue.status())
        if method != "POST" or path not in ("/prepare", "/images"):
            return respond("404 Not Found", {"error": "Unknown endpoint"})
        if environ.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower() != "application/json":
            return respond("415 Unsupported Media Type", {"error": "Expected application/json"})
        try:
            try:
                length = int(environ.get("CONTENT_LENGTH", "0"))
            except ValueError:
                return respond("400 Bad Request", {"error": "Invalid request size"})
            if not 0 < length <= 4 * 1024 * 1024:
                return respond("413 Payload Too Large", {"error": "Invalid request size"})
            raw = environ["wsgi.input"].read(length)
            if len(raw) != length:
                return respond("400 Bad Request", {"error": "Incomplete request"})
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                return respond("400 Bad Request", {"error": "Invalid JSON payload"})
            result = queue.prepare(payload) if path == "/prepare" else queue.supply_images(payload)
            return respond("200 OK", result)
        except ValidationError as exc:
            return respond("400 Bad Request", {"error": str(exc)})
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                logger.warning("Queue is busy while serving %s: %s", path, exc)
                return respond("503 Service Unavailable", {"error": "The queue is busy. Try again."})
            logger.exception("Queue operation failed while serving %s", path)
            return respond("500 Internal Server Error", {"error": "Internal server error"})
        except Exception:
            logger.exception("Unhandled error while serving %s", path)
            return respond("500 Internal Server Error", {"error": "Internal server error"})

    return app


def create_app():
    return build_app(configured_queue(), required("MIRROR_TOKEN"))


def configured_wordpress() -> WordPress:
    return WordPress(
        os.environ.get("WORDPRESS_PATH", ""),
        _environment_id("WORDPRESS_AUTHOR_ID"),
        _environment_id("WORDPRESS_CATEGORY_ID"),
        _environment_id("WORDPRESS_TAG_ID"),
        os.environ.get("WP_CLI", "wp"),
    )


def _environment_id(name: str) -> int:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else 0


def run_worker(queue):
    # Production runs on Linux. flock ensures a second timer invocation cannot
    # reset a still-running job or race a WordPress side effect.
    import fcntl

    state = queue.path.parent
    wordpress = WordPress(
        required("WORDPRESS_PATH"),
        int(required("WORDPRESS_AUTHOR_ID")),
        int(os.environ.get("WORDPRESS_CATEGORY_ID", "0")),
        int(os.environ.get("WORDPRESS_TAG_ID", "0")),
        os.environ.get("WP_CLI", "wp"),
    )
    omit_people = os.environ.get("OMIT_TRAILING_PERSON_TAGS", "true").lower() != "false"
    with (state / "worker.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        queue.recover()
        while process_one(queue, wordpress, state, omit_trailing_people=omit_people):
            pass


def run_doctor() -> int:
    report = doctor.run(dict(os.environ), configured_wordpress())
    for check in report.checks:
        print(f"{'ok  ' if check.ok else 'FAIL'} {check.name}: {check.detail}")
    return 0 if report.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LinkedIn to WordPress mirror")
    parser.add_argument(
        "command", choices=("serve", "work", "status", "retry", "fetch", "reconcile", "doctor", "report")
    )
    parser.add_argument("urn", nargs="?", help="LinkedIn post URN for retry or fetch")
    parser.add_argument("--all", action="store_true", dest="all_jobs", help="Retry every failed job")
    parser.add_argument("--json", action="store_true", help="Print the report or reconciliation as JSON")
    parser.add_argument("--port", type=int, default=8765, help="Development server port")
    parser.add_argument("--config", metavar="PATH", help="Settings file (default: /etc/linkedin-mirror/environment)")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.config)
        if os.geteuid() == 0:
            drop_privileges(settings.values)
        else:
            os.environ.update(settings.values)
    except (SettingsError, PrivilegeError) as exc:
        print(f"linkedin-wordpress-mirror: {exc}", file=sys.stderr)
        return 2
    try:
        return dispatch(args, parser)
    except ConfigurationError as exc:
        print(f"linkedin-wordpress-mirror: {exc}", file=sys.stderr)
        return 2


def dispatch(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.command == "doctor":
        return run_doctor()
    if args.command == "serve":
        with make_server("127.0.0.1", args.port, create_app()) as server:
            server.serve_forever()
    elif args.command == "work":
        run_worker(configured_queue())
    elif args.command == "retry":
        if bool(args.urn) == args.all_jobs:
            parser.error("give one job URN or --all")
        try:
            count = configured_queue().retry(args.urn, all=args.all_jobs)
        except ValueError as exc:
            parser.error(str(exc))
        print(f"Retried {count} job(s)")
    elif args.command == "fetch":
        if not args.urn:
            parser.error("give one LinkedIn post URN to fetch")
        try:
            result = fetch_post(configured_queue(), configured_wordpress(), args.urn)
        except ValueError as exc:
            parser.error(str(exc))
        except WordPressError as exc:
            print(f"Cannot fetch {args.urn}: {exc}", file=sys.stderr)
            return 1
        print(result.message, file=sys.stdout if result.ok else sys.stderr)
        return 0 if result.ok else 1
    elif args.command == "reconcile":
        try:
            report = compare(configured_queue(), configured_wordpress())
        except (ValueError, sqlite3.Error, RuntimeError) as exc:
            print(f"Cannot compare the queue with WordPress: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(format_report(report))
        return 0
    elif args.command == "report":
        report = configured_queue().report()
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print_report(report)
    else:
        print(json.dumps(configured_queue().status(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
