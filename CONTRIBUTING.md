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
python -m unittest discover -s tests -v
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

## Pull requests

Each pull request should make one focused change and keep CI green. Fixes
and new behaviour need a test; if you add or change a check, update this
file. Changes to documented behaviour belong in the README or `docs/`.

If an AI model wrote most of a change, say which model and tool in the
commits (a `Co-Authored-By:` trailer) and in the pull request description.
That is fine, and it helps the review.
