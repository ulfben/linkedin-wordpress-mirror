import os
import sqlite3
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from linkedin_mirror import doctor
from linkedin_mirror.__main__ import main
from linkedin_mirror.queue import Queue
from linkedin_mirror.wordpress import WordPressError

ORG = "urn:li:organization:123"
FACTS = {"author": 1, "category": 2, "tag": 3, "uploads": True}


class FakeWordPress:
    def __init__(self, wp, facts=None, error=None):
        self.wp = wp
        self.facts = FACTS if facts is None else facts
        self.error = error

    def doctor(self):
        if self.error:
            raise self.error
        return self.facts


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.state.chmod(0o700)
        self.site = self.root / "wordpress"
        self.site.mkdir()
        self.wp = self.fake_program(self.root / "wp")

    def tearDown(self):
        self.tmp.cleanup()

    def fake_program(self, path, code=0, output=""):
        body = f"#!/bin/sh\n{output}exit {code}\n"
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def config(self, **overrides):
        values = {
            "LINKEDIN_ORGANIZATION_URN": ORG,
            "MIRROR_TOKEN": "x" * 32,
            "MIRROR_STATE_DIR": str(self.state),
            "WORDPRESS_PATH": str(self.site),
            "WORDPRESS_AUTHOR_ID": "1",
            "WORDPRESS_CATEGORY_ID": "2",
            "WORDPRESS_TAG_ID": "3",
            "WP_CLI": str(self.wp),
        }
        values.update(overrides)
        return values

    def wordpress(self, **kwargs):
        return FakeWordPress(str(self.wp), **kwargs)

    def check(self, report, name):
        return next(check for check in report.checks if check.name == name)

    def queue_file(self, version=4):
        path = self.state / "queue.sqlite3"
        Queue(path, ORG)
        if version != 4:
            db = sqlite3.connect(path)
            try:
                db.execute(f"PRAGMA user_version={version}")
                db.commit()
            finally:
                db.close()
            path.chmod(0o600)
        return path

    def test_every_check_passes_for_a_valid_configuration(self):
        report = doctor.run(self.config(), self.wordpress())
        self.assertTrue(report.ok)
        self.assertEqual(
            [check.name for check in report.checks],
            ["organization URN", "receiver token", "state directory", "queue database", "WP-CLI", "WordPress"],
        )
        self.assertFalse((self.state / "queue.sqlite3").exists())

    def test_organization_and_token_are_validated(self):
        report = doctor.run(self.config(LINKEDIN_ORGANIZATION_URN="", MIRROR_TOKEN="short"), self.wordpress())
        self.assertFalse(self.check(report, "organization URN").ok)
        self.assertFalse(self.check(report, "receiver token").ok)
        report = doctor.run(self.config(LINKEDIN_ORGANIZATION_URN="urn:li:member:1"), self.wordpress())
        self.assertIn("organization URN", self.check(report, "organization URN").detail)

    def test_missing_or_public_state_directory_fails(self):
        missing = self.root / "missing"
        report = doctor.run(self.config(MIRROR_STATE_DIR=str(missing)), self.wordpress())
        self.assertFalse(self.check(report, "state directory").ok)
        self.assertFalse(missing.exists())
        self.state.chmod(0o755)
        report = doctor.run(self.config(), self.wordpress())
        self.assertFalse(self.check(report, "state directory").ok)
        self.assertIn("group or others", self.check(report, "state directory").detail)

    def test_an_existing_queue_is_read_without_changing_it(self):
        path = self.queue_file()
        contents = path.read_bytes()
        report = doctor.run(self.config(), self.wordpress())
        self.assertTrue(report.ok)
        self.assertIn("schema version 4", self.check(report, "queue database").detail)
        self.assertEqual(path.read_bytes(), contents)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_public_queue_database_fails(self):
        self.queue_file().chmod(0o644)
        report = doctor.run(self.config(), self.wordpress())
        self.assertFalse(self.check(report, "queue database").ok)

    def test_an_older_schema_reports_the_upgrade(self):
        self.queue_file(version=2)
        report = doctor.run(self.config(), self.wordpress())
        self.assertTrue(report.ok)
        self.assertIn("upgrades to 4", self.check(report, "queue database").detail)

    def test_a_newer_schema_fails(self):
        self.queue_file(version=99)
        report = doctor.run(self.config(), self.wordpress())
        self.assertFalse(self.check(report, "queue database").ok)
        self.assertIn("newer than this code", self.check(report, "queue database").detail)

    def test_a_failing_wp_cli_is_reported(self):
        failing = self.fake_program(self.root / "failing-wp", code=1)
        report = doctor.run(self.config(WP_CLI=str(failing)), FakeWordPress(str(failing)))
        self.assertFalse(self.check(report, "WP-CLI").ok)
        self.assertFalse(self.check(report, "WordPress").ok)

    def test_wordpress_ids_and_uploads_are_checked(self):
        report = doctor.run(self.config(), self.wordpress(facts={**FACTS, "author": 0}))
        self.assertIn("user 1 does not exist", self.check(report, "WordPress").detail)
        report = doctor.run(self.config(), self.wordpress(facts={**FACTS, "category": 0}))
        self.assertIn("category 2 does not exist", self.check(report, "WordPress").detail)
        report = doctor.run(self.config(), self.wordpress(facts={**FACTS, "uploads": False}))
        self.assertIn("not writable", self.check(report, "WordPress").detail)
        report = doctor.run(self.config(WORDPRESS_AUTHOR_ID=""), self.wordpress(facts={**FACTS, "author": 0}))
        self.assertIn("Set WORDPRESS_AUTHOR_ID", self.check(report, "WordPress").detail)
        report = doctor.run(self.config(WORDPRESS_AUTHOR_ID="admin"), self.wordpress())
        self.assertIn("positive number", self.check(report, "WordPress").detail)

    def test_a_zero_category_or_tag_is_skipped(self):
        facts = {**FACTS, "category": 0, "tag": 0}
        report = doctor.run(self.config(WORDPRESS_CATEGORY_ID="0", WORDPRESS_TAG_ID="0"), self.wordpress(facts=facts))
        self.assertTrue(report.ok)
        self.assertEqual(self.check(report, "WordPress").detail, "author 1")

    def test_a_wordpress_error_is_reported(self):
        wordpress = self.wordpress(error=WordPressError("WordPress operation doctor failed: invalid site"))
        report = doctor.run(self.config(), wordpress)
        self.assertFalse(self.check(report, "WordPress").ok)
        self.assertIn("invalid site", self.check(report, "WordPress").detail)

    def test_the_command_prints_one_line_per_check(self):
        program = self.fake_program(
            self.root / "wp-json",
            output='echo \'--LINKEDIN-MIRROR-JSON--\'\necho \'{"author":1,"category":2,"tag":3,"uploads":true}\'\n',
        )
        out = StringIO()
        with (
            patch.dict(os.environ, self.config(WP_CLI=str(program)), clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "doctor"]),
            redirect_stdout(out),
        ):
            self.assertEqual(main(), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertTrue(all(line.startswith("ok  ") for line in lines), lines)

    def test_the_command_exits_non_zero_after_a_failure(self):
        out = StringIO()
        with (
            patch.dict(os.environ, self.config(MIRROR_TOKEN=""), clear=False),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "doctor"]),
            redirect_stdout(out),
        ):
            self.assertEqual(main(), 1)
        self.assertIn("FAIL receiver token", out.getvalue())


if __name__ == "__main__":
    unittest.main()
