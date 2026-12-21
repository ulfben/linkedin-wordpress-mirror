import os
import subprocess
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


class WordPressRequiredSwitchTests(unittest.TestCase):
    def run_integration(self, required):
        env = dict(os.environ)
        env.pop("WORDPRESS_TEST_PATH", None)
        env.pop("WORDPRESS_TEST_REQUIRED", None)
        if required:
            env["WORDPRESS_TEST_REQUIRED"] = "1"
        return subprocess.run(
            [sys.executable, "-m", "unittest", "tests.test_wordpress_integration", "-v"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_missing_wordpress_skips_by_default(self):
        result = self.run_integration(required=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped", result.stderr.lower())

    def test_missing_wordpress_fails_when_required(self):
        result = self.run_integration(required=True)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("skipped", result.stderr.lower())
        self.assertIn("WORDPRESS_TEST_REQUIRED", result.stderr)


if __name__ == "__main__":
    unittest.main()
