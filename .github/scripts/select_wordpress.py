#!/usr/bin/env python3
"""Pick the WordPress release to install for the integration tests."""

import json
import re
import sys
import urllib.parse
import urllib.request

VERSION_CHECK = "https://api.wordpress.org/core/version-check/1.7/"


def parse_version(version: object) -> tuple[int, ...]:
    match = re.match(r"(\d+(?:\.\d+)*)", str(version))
    if not match:
        raise ValueError(f"Unrecognised WordPress version: {version!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def prerelease_number(version: object) -> int:
    match = re.search(r"(?:RC|beta)(\d+)", str(version), re.IGNORECASE)
    return int(match.group(1)) if match else 0


def stable_offer(offers: list[dict]) -> dict:
    for offer in offers:
        if offer.get("response") == "upgrade" and offer.get("version") and offer.get("download"):
            return offer
    for offer in offers:
        if offer.get("version") and offer.get("download"):
            return offer
    raise RuntimeError("WordPress did not return a stable release offer")


def coming_offer(latest_version: str, offers_by_channel: dict[str, list[dict]]) -> dict:
    latest = parse_version(latest_version)
    for channel in ("rc", "beta"):
        candidates = [
            offer
            for offer in offers_by_channel.get(channel, [])
            if offer.get("version") and offer.get("download") and parse_version(offer["version"]) > latest
        ]
        if candidates:
            return max(
                candidates,
                key=lambda offer: (parse_version(offer["version"]), prerelease_number(offer["version"])),
            )
    for offer in offers_by_channel.get("development", []):
        if offer.get("version") and offer.get("download") and parse_version(offer["version"]) > latest:
            return offer
    raise RuntimeError("WordPress did not return a beta, release candidate or nightly build")


def fetch_offers(channel: str | None = None, version: str | None = None) -> list[dict]:
    query = {"locale": "en_US", "php": "8.3", "mysql": "10.11"}
    if version:
        query["version"] = version
    if channel:
        query["channel"] = channel
    request = urllib.request.Request(
        f"{VERSION_CHECK}?{urllib.parse.urlencode(query)}",
        headers={"User-Agent": "linkedin-wordpress-mirror-ci"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310 - fixed HTTPS URL
        payload = json.load(response)
    offers = payload.get("offers")
    if not isinstance(offers, list):
        raise RuntimeError("WordPress version check did not return an offers list")
    return offers


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    target = args[0] if args else "latest"
    if target not in ("latest", "coming"):
        print("Usage: select_wordpress.py [latest|coming]", file=sys.stderr)
        return 2

    stable = stable_offer(fetch_offers())
    if target == "latest":
        chosen = stable
    else:
        latest_version = str(stable["version"])
        chosen = coming_offer(
            latest_version,
            {
                "rc": fetch_offers("rc", latest_version),
                "beta": fetch_offers("beta", latest_version),
                "development": fetch_offers("development", latest_version),
            },
        )
    print(f"version={chosen['version']}")
    print(f"download={chosen['download']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
