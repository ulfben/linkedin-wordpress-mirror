# Contributing

Thanks for taking a look. The [roadmap](docs/roadmap.md) says what the project
is meant to be and what comes next.

## Set up

Use Python 3.11 or newer, then install the package with the development
tools:

```sh
pip install -e '.[dev]'
```

PHP 8.3 is needed for the WordPress adapter tests. Without `php` on `PATH`, they
are skipped.

The tests use made-up LinkedIn data. They need no accounts or tokens.

## Local checks

Run these from the root of the repository before pushing. CI runs them too:

```sh
python -m coverage run --branch --source=linkedin_mirror -m unittest discover -s tests -v
python -m coverage report --show-missing
ruff check .
ruff format --check .
mypy linkedin_mirror
bandit -q -c pyproject.toml -r linkedin_mirror
python make/build_blueprints.py && git diff --exit-code -- make
php -l linkedin_mirror/wordpress.php
```

`build_blueprints.py` creates the Make blueprints. Change that file, not the
JSON, and commit both.

## WordPress tests

`tests/test_wordpress_integration.py` imports into a real WordPress. With
Docker:

```sh
tests/wordpress/run-local.sh
```

It creates a temporary WordPress and removes it afterwards. The first run
downloads what it needs. Without Docker, set `WORDPRESS_TEST_PATH` to a
disposable installation; without that, the tests are skipped.

CI runs them on every pull request, and every week against the coming WordPress
version too. GitHub turns the weekly run off after 60 days without activity;
turn it on again in the Actions tab.

## Pull requests

Each pull request should make one focused change and keep CI green. Fixes
and new behaviour need a test; if you add or change a check, update this
file. Changes to documented behaviour belong in the README or `docs/`.

If an AI model wrote most of a change, say which model and tool in the
commits (a `Co-Authored-By:` trailer) and in the pull request description.
That is fine, and it helps the review.
