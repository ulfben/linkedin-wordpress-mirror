import json
from pathlib import Path
import unittest

from make.build_blueprints import main_bridge, recovery_bridge


class BlueprintTests(unittest.TestCase):
    def test_generated_files_and_account_neutrality(self):
        directory = Path(__file__).resolve().parents[1] / "make"
        for name, blueprint in [("acquisition", main_bridge()), ("recovery", recovery_bridge())]:
            self.assertEqual(json.loads((directory / f"{name}.blueprint.json").read_text(encoding="utf-8")), blueprint)
            serialized = json.dumps(blueprint)
            self.assertNotIn("__IMTCONN__", serialized)
            self.assertNotIn("custom-js", serialized)
            self.assertNotIn("wordpress:", serialized)
            self.assertIn("REPLACE_WITH_MIRROR_TOKEN", serialized)
        self.assertEqual(main_bridge()["flow"][0]["parameters"]["limit"], 20)
