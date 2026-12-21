# Roadmap

Planned work on LinkedIn WordPress Mirror, in order. Each step is one or more
pull requests, and a step starts when the one before it is merged. Tick an
item when its pull request is merged, and link the pull request.

## 1. Documentation for new users

Make it possible to go from nothing to a first imported draft by following
the documentation alone. The README keeps its opening.

- [ ] Setting up Make and the LinkedIn connection: what access is needed,
      finding the organisation URN, importing and configuring both
      blueprints, and a first one-post test run.
- [ ] How the importer works through an existing back catalogue, and what to
      expect from scheduled runs.
- [ ] A configuration reference: every environment variable, whether it is
      required, its default and what it does.
- [ ] Running it as a service: a service user, the state directory, systemd
      units for the receiver and the worker timer, and the environment file.
- [ ] Troubleshooting, updating and uninstalling.
- [ ] A security note: the bridge token and how to rotate it, TLS and
      loopback, file permissions, and content from LinkedIn being untrusted.

## 2. Quality checks

Let CI catch problems before review. CI stays green at the end of every pull
request.

- [ ] Ruff for linting and formatting, mypy for types and bandit for security
      checks, configured in `pyproject.toml`, with the existing code made to
      pass them.
- [ ] CI on Python 3.11, 3.12 and 3.13, actions pinned to commits, and
      Dependabot for the actions.
- [ ] Package metadata (licence, links, classifiers) and development
      dependencies.
- [ ] Tests for code that has none yet: image downloads, page titles, the
      worker, the HTTP bridge, the queue status and the WordPress adapter's
      media import.
- [ ] A contributing guide with the local checks.

## 3. Reliability and safety fixes

Each fix comes with a test that fails without it.

- [ ] A post LinkedIn can't return, or one with unexpected metadata, no
      longer blocks the other posts in its batch.
- [ ] A job that keeps failing stops being retried, and its error says what
      went wrong.
- [ ] An image that is permanently unavailable no longer leaves its post
      pending without explanation.
- [ ] Square brackets in post text can't become WordPress shortcodes.
- [ ] WP-CLI errors reach the log, and stray output can't break the import.
- [ ] Smaller hardening: a busy queue returns "try again", the state
      directory and database are private, and fetching page titles refuses
      every form of internal address.

## 4. Code structure

Simplify the code without changing what it does; the tests from steps 2 and
3 guard the behaviour.

- [ ] Split `transform.py` into text, links, rendering and images.
- [ ] One shared helper for requests that follow redirects by hand.
- [ ] Separate validating a batch from saving it in the queue.
- [ ] Split the worker's import into steps with narrow error handling.
- [ ] Look up existing WordPress posts by their source first, and search
      post content only as a fallback.
