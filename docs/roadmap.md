# Roadmap

Planned work on LinkedIn WordPress Mirror, in order. Each step is one or more
pull requests, and a step starts when the one before it is merged. Tick an
item when its pull request is merged, and link the pull request.

## 1. Documentation for new users

Make it possible to go from nothing to a first imported draft by following
the documentation alone. The README keeps its opening.

- [x] Setting up Make and the LinkedIn connection: what access is needed,
      finding the organisation URN, importing and configuring both
      blueprints, and a first one-post test run.
- [x] How the importer works through an existing back catalogue, and what to
      expect from scheduled runs.
- [x] A configuration reference: every environment variable, whether it is
      required, its default and what it does.
- [x] Running it as a service: a service user, the state directory, systemd
      units for the receiver and the worker timer, and the environment file.
- [x] Troubleshooting, updating and uninstalling.
- [x] A security note: the bridge token and how to rotate it, TLS and
      loopback, file permissions, and content from LinkedIn being untrusted.

Done in [#1](https://github.com/ulfben/linkedin-wordpress-mirror/pull/1).

## 2. Quality checks

Let CI catch problems before review. CI stays green at the end of every pull
request.

- [x] Ruff for linting and formatting, mypy for types and bandit for security
      checks, configured in `pyproject.toml`, with the existing code made to
      pass them.
- [x] CI on Python 3.11, 3.12 and 3.13, actions pinned to commits, and
      Dependabot for the actions.
- [x] Package metadata (licence, links, classifiers), development
      dependencies, and ignore rules for the tools' caches.
- [x] Tests for code that has none yet: image downloads, page titles, the
      worker, the HTTP bridge, the queue status and the WordPress adapter's
      media import and duplicate detection.
- [x] Test modules that can also be run one at a time, not only through
      discovery.
- [x] A contributing guide with the local checks.

Done in [#3](https://github.com/ulfben/linkedin-wordpress-mirror/pull/3).

## 3. Reliability and safety fixes

Each fix comes with a test that fails without it.

- [x] A post LinkedIn can't return, or one with unexpected metadata, no
      longer blocks the other posts in its batch.
      [#6](https://github.com/ulfben/linkedin-wordpress-mirror/pull/6)
- [x] A job that keeps failing stops being retried, and its error says what
      went wrong.
      [#7](https://github.com/ulfben/linkedin-wordpress-mirror/pull/7)
- [x] An image that is permanently unavailable no longer leaves its post
      pending without explanation.
      [#8](https://github.com/ulfben/linkedin-wordpress-mirror/pull/8)
- [x] Square brackets in post text can't become WordPress shortcodes.
      [#9](https://github.com/ulfben/linkedin-wordpress-mirror/pull/9)
- [x] WP-CLI errors reach the log, and stray output can't break the import.
      [#10](https://github.com/ulfben/linkedin-wordpress-mirror/pull/10)
- [x] A post deleted in WordPress while the importer looks for duplicates
      no longer causes a PHP error.
      [#11](https://github.com/ulfben/linkedin-wordpress-mirror/pull/11)
- [x] A busy queue returns "try again", and a server error is no longer
      reported as invalid JSON.
      [#12](https://github.com/ulfben/linkedin-wordpress-mirror/pull/12)
- [x] The state directory and database are private whatever the umask.
      [#13](https://github.com/ulfben/linkedin-wordpress-mirror/pull/13)
- [x] Fetching page titles refuses every form of internal address,
      including IPv6 transition addresses.
      [#14](https://github.com/ulfben/linkedin-wordpress-mirror/pull/14)
- [x] Each shortened link gets its own time limit, so a post with many links
      doesn't lose the titles of the last ones.
      [#15](https://github.com/ulfben/linkedin-wordpress-mirror/pull/15)

## 4. Code structure

Simplify the code without changing what it does; the tests from steps 2 and
3 guard the behaviour.

- [x] Split `transform.py` into text, links, rendering and images.
      [#17](https://github.com/ulfben/linkedin-wordpress-mirror/pull/17)
- [x] One shared helper for requests that follow redirects by hand.
      [#18](https://github.com/ulfben/linkedin-wordpress-mirror/pull/18)
- [x] Separate validating a batch from saving it in the queue.
      [#19](https://github.com/ulfben/linkedin-wordpress-mirror/pull/19)
- [x] Split the worker's import into steps with narrow error handling.
      [#20](https://github.com/ulfben/linkedin-wordpress-mirror/pull/20)
- [x] Look up existing WordPress posts by their source first, and search
      post content only as a fallback.
      [#21](https://github.com/ulfben/linkedin-wordpress-mirror/pull/21)
- [x] Move the dates plugin out of the Python package into a folder of its
      own, and make `make/` an explicit package.
      [#22](https://github.com/ulfben/linkedin-wordpress-mirror/pull/22)

## 5. Under consideration

Not planned yet; each needs a decision first.

- [ ] Update an imported draft when its LinkedIn post is edited. Today the
      first import is kept.
- [ ] Import a post without an image that is permanently unavailable,
      behind a setting, instead of holding the post back.
