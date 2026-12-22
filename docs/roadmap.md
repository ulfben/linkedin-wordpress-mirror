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

## 5. Reliability fixes

Make the importer survive bad input and keep a record of what it could not
import.

- [x] An unexpected failure in one job, including an invalid image expiry,
      is recorded, and the worker moves on to the next job.
      [#27](https://github.com/ulfben/linkedin-wordpress-mirror/pull/27)
- [x] An image LinkedIn reports in its error map is retried three times and
      then blocks its post, like an unavailable image.
      [#28](https://github.com/ulfben/linkedin-wordpress-mirror/pull/28)
- [x] Posts LinkedIn rejects are recorded with their reason and how often
      they were seen; a post deleted on LinkedIn is dropped.
      [#29](https://github.com/ulfben/linkedin-wordpress-mirror/pull/29)
- [x] Square brackets in link addresses are percent-encoded, so a URL cannot
      become a WordPress shortcode.
      [#30](https://github.com/ulfben/linkedin-wordpress-mirror/pull/30)
- [x] Pull-request CI runs once, and Dependabot also updates the Python
      development dependencies.
      [#31](https://github.com/ulfben/linkedin-wordpress-mirror/pull/31)
- [x] Links to error pages, such as closed job ads, show their address
      instead of the error page's title.
      [#33](https://github.com/ulfben/linkedin-wordpress-mirror/pull/33)

## 6. Tests against a real WordPress

Run the WordPress side of the importer against a disposable WordPress in CI.

- [x] A CI job installs WordPress and MariaDB and checks drafts, media,
      duplicate detection and shortcode escaping against the real functions;
      contributors can run it with Docker or skip it with a clear message.
      [#34](https://github.com/ulfben/linkedin-wordpress-mirror/pull/34)
- [x] A draft left half-written by an interrupted import is recognised and
      completed on the next run instead of being treated as finished.
      [#35](https://github.com/ulfben/linkedin-wordpress-mirror/pull/35)
- [x] Duplicate detection checks every content match, not just the first two.
      [#36](https://github.com/ulfben/linkedin-wordpress-mirror/pull/36)
- [x] Attachments are found by their stored LinkedIn metadata instead of
      their editable title.
      [#37](https://github.com/ulfben/linkedin-wordpress-mirror/pull/37)

## 7. Maintainability, development tools and hardening

Make the queue schema and the development setup easier to reason about, and
document a tighter deployment.

- [x] Database changes are applied as ordered, versioned migrations; an
      existing queue opens unchanged.
      [#40](https://github.com/ulfben/linkedin-wordpress-mirror/pull/40)
- [x] CI reports branch coverage, checks that a built wheel contains the PHP
      adapter and runs its command, and tests Python 3.14.
      [#41](https://github.com/ulfben/linkedin-wordpress-mirror/pull/41)
- [x] The deployment guide shows a root-owned application, sandboxed systemd
      units, how to keep Make from retaining post data, and the cost of a
      separate receiver user.
      [#42](https://github.com/ulfben/linkedin-wordpress-mirror/pull/42)
- [x] A slow DNS lookup or server cannot hold the worker past the time
      budget for a post.
      [#43](https://github.com/ulfben/linkedin-wordpress-mirror/pull/43)

## 8. Operator tools and releases

Help an operator see what happened and install a known version.

- [ ] A `doctor` command checks the configuration, state directory, WP-CLI,
      WordPress access and upload permissions before the first import.
- [ ] `status` explains why each pending job waits: its images, last error
      and next retry.
- [ ] An archive report counts posts seen, imported, rejected, skipped and
      blocked, with reasons.
- [ ] The project has a version number, a changelog, a first tagged release,
      and install and upgrade instructions that use tags.

## Before the first release

Fixes from an outside review, each with a test that fails without it.

- [x] A draft is completed only when the importer can prove it started it;
      an unfinished draft carries a reserved placeholder slug until it is
      finished, so a legacy draft found by slug or attribution is left alone.
      [#49](https://github.com/ulfben/linkedin-wordpress-mirror/pull/49)
- [x] A queue migration runs under one write lock, so two processes opening
      an old queue at the same moment cannot both migrate it.
      [#50](https://github.com/ulfben/linkedin-wordpress-mirror/pull/50)
- [x] Transient image failures, such as `429`, `5xx` and a missing status,
      are retried with the existing backoff instead of counting towards the
      three-strike block.
      [#51](https://github.com/ulfben/linkedin-wordpress-mirror/pull/51)
- [x] A successful acquisition of a rejected post clears its stale rejection
      record.
      [#52](https://github.com/ulfben/linkedin-wordpress-mirror/pull/52)
- [x] A cached attachment is confirmed against WordPress before reuse; if it
      was deleted there, the image is imported again.
      [#54](https://github.com/ulfben/linkedin-wordpress-mirror/pull/54)
- [x] Shortcodes cannot run from image alt text or media URLs.
      [#55](https://github.com/ulfben/linkedin-wordpress-mirror/pull/55)
- [x] One absolute deadline bounds each HTTP request, including servers that
      trickle headers one byte at a time.
      [#56](https://github.com/ulfben/linkedin-wordpress-mirror/pull/56)
- [x] Internal errors get a generic HTTP response; only validation messages
      meant for the caller reach it.
      [#57](https://github.com/ulfben/linkedin-wordpress-mirror/pull/57)
- [x] The WordPress integration job fails instead of skipping when WordPress
      is missing, and coverage measures the application alone.
      [#58](https://github.com/ulfben/linkedin-wordpress-mirror/pull/58)

## 9. Under consideration

Not planned yet; each needs a decision first.

- [ ] Update an imported draft when its LinkedIn post is edited. Today the
      first import is kept.
- [ ] Import a post without an image that is permanently unavailable,
      behind a setting, and put a visible note in the draft naming the
      missing image.
- [ ] Fetch or retry a specific post by its LinkedIn URN, without resetting
      the acquisition scenario.
- [ ] Reconcile the queue with WordPress after a restore or a manual
      deletion.
- [ ] Report content the importer leaves out, such as native videos and
      documents.
