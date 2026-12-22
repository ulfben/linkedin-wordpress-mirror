import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "select_wordpress.py"
SPEC = importlib.util.spec_from_file_location("select_wordpress", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
select_wordpress = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(select_wordpress)


def offer(version, response="autoupdate", download=None):
    return {
        "version": version,
        "response": response,
        "download": download or f"https://downloads.wordpress.org/release/wordpress-{version}.zip",
    }


class WordPressVersionSelectionTests(unittest.TestCase):
    def test_stable_offer_prefers_the_upgrade_entry(self):
        chosen = select_wordpress.stable_offer(
            [
                offer("7.2", response="autoupdate"),
                offer("7.2", response="upgrade"),
                offer("7.1.5"),
            ]
        )
        self.assertEqual(chosen["version"], "7.2")
        self.assertEqual(chosen["response"], "upgrade")

    def test_coming_offer_prefers_the_newest_release_candidate(self):
        chosen = select_wordpress.coming_offer(
            "7.2",
            {
                "rc": [offer("7.3-RC1"), offer("7.3-RC10"), offer("7.2-RC6")],
                "beta": [offer("7.3-beta9")],
                "development": [offer("7.3-alpha-123")],
            },
        )
        self.assertEqual(chosen["version"], "7.3-RC10")

    def test_coming_offer_uses_beta_when_there_is_no_release_candidate(self):
        chosen = select_wordpress.coming_offer(
            "7.2",
            {
                "rc": [offer("7.2-RC6")],
                "beta": [offer("7.3-beta1"), offer("7.3-beta4")],
                "development": [offer("7.3-alpha-123")],
            },
        )
        self.assertEqual(chosen["version"], "7.3-beta4")

    def test_coming_offer_uses_nightly_when_there_is_no_beta_or_release_candidate(self):
        nightly = offer(
            "7.3-alpha-66099",
            response="development",
            download="https://wordpress.org/nightly-builds/wordpress-latest.zip",
        )
        chosen = select_wordpress.coming_offer(
            "7.2",
            {"rc": [offer("7.2-RC6")], "beta": [offer("7.2-beta5")], "development": [nightly]},
        )
        self.assertEqual(chosen["version"], "7.3-alpha-66099")
        self.assertIn("/nightly-builds/", chosen["download"])

    def test_coming_offer_refuses_when_nothing_is_newer_than_the_release(self):
        with self.assertRaisesRegex(RuntimeError, "beta, release candidate or nightly"):
            select_wordpress.coming_offer(
                "7.2",
                {"rc": [offer("7.2-RC6")], "beta": [offer("7.2-beta5")], "development": [offer("7.2")]},
            )


if __name__ == "__main__":
    unittest.main()
