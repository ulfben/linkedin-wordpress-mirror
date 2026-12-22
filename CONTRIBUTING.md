# Contributing

Thanks for taking a look. This is a small, self-hosted importer, and the
checks below are what CI runs.

## Set up

Use Python 3.11 or newer, then install the package with the development
tools:

```sh
pip install -e '.[dev]'
```

PHP 8.3 is needed for the WordPress adapter checks. If it is not installed
locally, run those checks in a container (see below).

## Local checks

Run this block from the root of the repository before pushing; it matches
CI:

```sh
python -m coverage run --branch --source=linkedin_mirror -m unittest discover -s tests -v
python -m coverage report --show-missing
ruff check .
ruff format --check .
mypy linkedin_mirror
bandit -q -c pyproject.toml -r linkedin_mirror
python make/build_blueprints.py && git diff --exit-code -- make
php -l linkedin_mirror/wordpress.php
php -l wordpress-plugin/linkedin-mirror-dates.php && php tests/test_wordpress_dates.php
```

The unit tests also run the adapter tests when `php` is on `PATH`; without
it they are skipped. With Docker:

```sh
docker run --rm -v "$PWD:/work" -w /work php:8.3-cli php -l linkedin_mirror/wordpress.php
docker run --rm -v "$PWD:/work" -w /work php:8.3-cli php -l wordpress-plugin/linkedin-mirror-dates.php
docker run --rm -v "$PWD:/work" -w /work php:8.3-cli php tests/test_wordpress_dates.php
```

To run the adapter unit tests with PHP from Docker, put a small wrapper
named `php` first on `PATH` that runs the container with `--entrypoint php`
and the repository mounted at the same path. Without that, the tests skip.

The blueprint check regenerates the Make blueprints and fails if the
checked-in files change. If you changed a blueprint on purpose, run
`python make/build_blueprints.py` and commit the result.

## WordPress integration tests

CI runs `tests/test_wordpress_integration.py` in a separate `wordpress` job
against a disposable WordPress installation. The module needs a WordPress
path in `WORDPRESS_TEST_PATH` and a working `wp` command. Without both it
skips with that message, so the normal unit-test command keeps working on a
machine without WordPress.

The same integration tests also run every week on a schedule against the
latest WordPress release and against the coming version: the newest release
candidate or beta when one exists, otherwise the nightly build. A failure
against the coming version is reported by the scheduled run without blocking
pull requests. The date tests call WordPress's own `bulk_edit_posts()` as an
administrator, without the date-preservation plugin installed; they prove
that bulk-publishing a Pending Review post keeps its original dates.

The `wordpress` job also sets `WORDPRESS_TEST_REQUIRED=1`. With that
variable set, a missing WordPress fails the run instead of skipping it, so
the integration job cannot pass by not running anything. Leave it unset
locally; `tests/test_wordpress_switch.py` checks both modes.

To run the same module locally, with Docker:

```sh
tests/wordpress/run-local.sh
```

The script builds a small Ubuntu image, starts MariaDB inside it, installs
WordPress, and runs the module against the real adapter. The first run needs
network access to install packages and download WordPress, and later runs
reuse the Docker layer cache. The container is removed when it exits.

The module also installs a test mu-plugin that registers `[gallery]`. It
checks that imported text and link addresses cannot invoke that shortcode,
as well as draft creation, media reuse, duplicate lookup and attachment
identity.

## Pull requests

Each pull request should make one focused change and keep CI green. Fixes
and new behaviour need a test; if you add or change a check, update this
file. Changes to documented behaviour belong in the README or `docs/`.

If an AI model wrote most of a change, say which model and tool in the
commits (a `Co-Authored-By:` trailer) and in the pull request description.
That is fine, and it helps the review.
