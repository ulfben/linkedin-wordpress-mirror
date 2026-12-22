import os
import stat
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from linkedin_mirror.__main__ import main
from linkedin_mirror.settings import SettingsError, load_settings


class SettingsFileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, text, name="environment", mode=0o600):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        path.chmod(mode)
        return path

    def load(self, path, environment=None, *, as_root=False):
        with patch.dict(os.environ, environment or {}, clear=True):
            return load_settings(path, environ=os.environ, as_root=as_root)

    def test_environment_values_win_over_the_file(self):
        path = self.write("LINKEDIN_ORGANIZATION_URN=file\nMIRROR_TOKEN=from-file\n")
        loaded = self.load(path, {"LINKEDIN_ORGANIZATION_URN": "environment"})
        self.assertEqual(loaded.values["LINKEDIN_ORGANIZATION_URN"], "environment")
        self.assertEqual(loaded.values["MIRROR_TOKEN"], "from-file")
        self.assertEqual(loaded.file_values["MIRROR_TOKEN"], "from-file")
        self.assertTrue(loaded.used_file)

    def test_blank_lines_comments_quotes_and_duplicates(self):
        path = self.write(
            "# a comment\n"
            "; another comment\n"
            "\n"
            "EMPTY=\n"
            "SPACED = value with spaces \n"
            "SINGLE='# and $HOME stay literal'\n"
            'DOUBLE="two words and \\"a quote\\""\n'
            "REPEATED=first\n"
            "REPEATED=second\n"
        )
        loaded = self.load(path)
        self.assertEqual(loaded.values["EMPTY"], "")
        self.assertEqual(loaded.values["SPACED"], "value with spaces")
        self.assertEqual(loaded.values["SINGLE"], "# and $HOME stay literal")
        self.assertEqual(loaded.values["DOUBLE"], 'two words and "a quote"')
        self.assertEqual(loaded.values["REPEATED"], "second")

    def test_a_bad_line_reports_its_number_without_its_content(self):
        path = self.write("MIRROR_TOKEN=do-not-print-this\nnot a setting\n")
        with self.assertRaises(SettingsError) as caught:
            self.load(path)
        message = str(caught.exception)
        self.assertIn("line 2", message)
        self.assertNotIn("do-not-print-this", message)
        self.assertNotIn("not a setting", message)

    def test_unclosed_quotes_are_refused(self):
        path = self.write("MIRROR_TOKEN='secret\n")
        with self.assertRaises(SettingsError) as caught:
            self.load(path)
        self.assertIn("line 1", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))

    def test_root_refuses_an_unsafe_owner_or_mode(self):
        path = self.write("MIRROR_TOKEN=secret\n", mode=0o666)
        with self.assertRaises(SettingsError) as caught:
            self.load(path, as_root=True)
        self.assertIn("owned by root", str(caught.exception))

        if os.geteuid() != 0:
            path.chmod(0o600)
            with self.assertRaises(SettingsError) as caught:
                self.load(path, as_root=True)
            self.assertIn("owned by root", str(caught.exception))

    @unittest.skipIf(os.geteuid() == 0, "root can read a mode 000 file")
    def test_an_unreadable_file_says_to_use_sudo(self):
        path = self.write("MIRROR_TOKEN=secret\n", mode=0o000)
        with self.assertRaises(SettingsError) as caught:
            self.load(path)
        self.assertIn("Run it with sudo", str(caught.exception))

    @unittest.skipIf(os.geteuid() == 0, "root can read a mode 000 file")
    def test_a_unit_runs_when_only_root_can_read_the_default_file(self):
        path = self.write("MIRROR_TOKEN=secret\n", mode=0o000)
        unit_environment = {
            "LINKEDIN_ORGANIZATION_URN": "urn:li:organization:123",
            "MIRROR_STATE_DIR": str(self.root / "state"),
        }
        with (
            patch("linkedin_mirror.settings.DEFAULT_SETTINGS_PATH", path),
            patch.dict(os.environ, unit_environment, clear=True),
            patch("sys.stdout", new=StringIO()) as output,
        ):
            self.assertEqual(main(["status"]), 0)
        self.assertIn("counts", output.getvalue())

    @unittest.skipIf(os.geteuid() == 0, "root can read a mode 000 file")
    def test_an_unreadable_default_file_still_says_to_use_sudo(self):
        path = self.write("LINKEDIN_ORGANIZATION_URN=urn:li:organization:123\n", mode=0o000)
        with (
            patch("linkedin_mirror.settings.DEFAULT_SETTINGS_PATH", path),
            patch.dict(os.environ, {}, clear=True),
            patch("sys.stderr", new=StringIO()) as error,
        ):
            self.assertEqual(main(["status"]), 2)
        self.assertIn("Run it with sudo", error.getvalue())

    def test_an_explicit_missing_file_is_an_error(self):
        with self.assertRaises(SettingsError) as caught:
            self.load(self.root / "missing")
        self.assertIn("does not exist", str(caught.exception))

    def test_a_default_missing_file_can_use_the_environment(self):
        missing = self.root / "missing"
        with patch("linkedin_mirror.settings.DEFAULT_SETTINGS_PATH", missing):
            loaded = self.load(None, {"MIRROR_STATE_DIR": "/state"})
        self.assertFalse(loaded.used_file)
        self.assertEqual(loaded.values["MIRROR_STATE_DIR"], "/state")

    def test_a_missing_required_setting_has_no_traceback(self):
        path = self.write("LINKEDIN_ORGANIZATION_URN=urn:li:organization:123\n")
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("sys.argv", ["linkedin-wordpress-mirror", "status", "--config", str(path)]),
            patch("sys.stderr", new=StringIO()) as error,
        ):
            self.assertEqual(main(), 2)
        self.assertIn("Set MIRROR_STATE_DIR", error.getvalue())
        self.assertNotIn("Traceback", error.getvalue())

    def test_a_command_reads_a_configured_file(self):
        path = self.write(
            f"LINKEDIN_ORGANIZATION_URN=urn:li:organization:123\nMIRROR_STATE_DIR={self.root / 'state'}\n"
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("sys.argv", ["linkedin-wordpress-mirror", "status", "--config", str(path)]),
            patch("sys.stdout", new=StringIO()) as output,
        ):
            self.assertEqual(main(), 0)
        self.assertIn("counts", output.getvalue())
        self.assertEqual(stat.S_IMODE((self.root / "state").stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
