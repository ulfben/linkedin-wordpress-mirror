import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from linkedin_mirror.__main__ import main
from linkedin_mirror.queue import Queue
from linkedin_mirror.reconcile import compare, format_report
from linkedin_mirror.wordpress import WordPressError
from tests.test_queue import batch
from tests.test_transform import ORG, raw_post


class ReconcileWordPress:
    def __init__(self, states=None, sources=None, imports=None):
        self.states = states or {}
        self.sources = sources or {}
        self.imports = list(imports or [])
        self.post_state_calls = []
        self.source_calls = []
        self.completed_calls = []
        self.error = None

    def post_states(self, ids):
        self.post_state_calls.append(list(ids))
        if self.error:
            raise self.error
        return {identifier: self.states[identifier] for identifier in ids if identifier in self.states}

    def posts_for_sources(self, urns):
        self.source_calls.append(list(urns))
        if self.error:
            raise self.error
        return [post for urn in urns for post in self.sources.get(urn, [])]

    def completed_imports(self, after_id=0, limit=100):
        self.completed_calls.append((after_id, limit))
        if self.error:
            raise self.error
        remaining = [item for item in self.imports if item["id"] > after_id]
        page = remaining[:limit]
        next_id = page[-1]["id"] if len(page) == limit else None
        return page, next_id


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.queue = Queue(self.root / "queue.sqlite3", ORG)

    def tearDown(self):
        self.tmp.cleanup()

    def imported(self, urn, wp_id):
        self.queue.prepare(batch(raw_post(urn)))
        self.queue.finish(urn, wp_id)

    def test_finds_one_of_each_difference(self):
        missing = "urn:li:share:1000000000000000011"
        trashed = "urn:li:share:1000000000000000012"
        reassigned = "urn:li:share:1000000000000000013"
        present = "urn:li:share:1000000000000000014"
        legacy = "urn:li:share:1000000000000000015"
        unknown = "urn:li:share:1000000000000000016"
        for urn, wp_id in (
            (missing, 11),
            (trashed, 12),
            (reassigned, 13),
            (present, 14),
            (legacy, 15),
        ):
            self.imported(urn, wp_id)

        wordpress = ReconcileWordPress(
            states={
                12: {"id": 12, "status": "trash", "source": trashed},
                13: {"id": 13, "status": "pending", "source": "urn:li:share:999"},
                14: {"id": 14, "status": "pending", "source": present},
                15: {"id": 15, "status": "pending", "source": ""},
            },
            imports=[
                {"id": 14, "urn": present},
                {"id": 16, "urn": unknown},
            ],
        )
        report = compare(self.queue, wordpress)
        self.assertEqual(report["counts"], {"missing": 1, "in_trash": 1, "reassigned": 1, "unknown_imports": 1})
        self.assertEqual(report["missing"], [{"urn": missing, "wp_id": 11}])
        self.assertEqual(report["in_trash"], [{"urn": trashed, "wp_id": 12}])
        self.assertEqual(
            report["reassigned"],
            [{"urn": reassigned, "wp_id": 13, "wordpress_source": "urn:li:share:999"}],
        )
        self.assertEqual(report["unknown_imports"], [{"urn": unknown, "wp_id": 16}])

    def test_imported_job_without_an_id_is_checked_by_source(self):
        urn = "urn:li:share:1000000000000000021"
        self.imported(urn, 21)
        with self.queue.connect() as db:
            db.execute("UPDATE jobs SET wp_id=NULL WHERE urn=?", (urn,))
        wordpress = ReconcileWordPress(sources={urn: [{"urn": urn, "id": 21, "status": "pending"}]})
        report = compare(self.queue, wordpress)
        self.assertEqual(report["counts"], {"missing": 0, "in_trash": 0, "reassigned": 0, "unknown_imports": 0})
        self.assertEqual(wordpress.post_state_calls, [])

    def test_asks_wordpress_in_bounded_batches(self):
        for index in range(205):
            urn = f"urn:li:share:{1000000000000100000 + index}"
            self.queue.prepare(batch(raw_post(urn)))
            self.queue.finish(urn, index + 1)
        states = {
            index: {"id": index, "status": "pending", "source": f"urn:li:share:{1000000000000100000 + index - 1}"}
            for index in range(1, 206)
        }
        imports = [{"id": 1000 + index, "urn": f"urn:li:share:{1000000000000200000 + index}"} for index in range(205)]
        wordpress = ReconcileWordPress(states=states, imports=imports)
        report = compare(self.queue, wordpress)
        self.assertEqual(report["counts"]["missing"] + report["counts"]["reassigned"], 0)
        self.assertEqual(report["counts"]["unknown_imports"], 205)
        self.assertEqual([len(call) for call in wordpress.post_state_calls], [100, 100, 5])
        self.assertEqual([call[1] for call in wordpress.completed_calls], [100, 100, 100])
        self.assertTrue(all(len(call) <= 100 for call in wordpress.post_state_calls))

    def test_does_not_change_the_queue(self):
        urn = "urn:li:share:1000000000000000031"
        self.imported(urn, 31)

        def snapshot():
            with self.queue.connect() as db:
                tables = [
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
                ]
                return {
                    table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in tables
                }

        before = snapshot()
        report = compare(self.queue, ReconcileWordPress(states={31: {"id": 31, "status": "pending", "source": urn}}))
        self.assertEqual(report["counts"], {"missing": 0, "in_trash": 0, "reassigned": 0, "unknown_imports": 0})
        self.assertEqual(snapshot(), before)

    def test_text_report_has_counts_ids_and_actions(self):
        urn = "urn:li:share:1000000000000000041"
        self.imported(urn, 41)
        text = format_report(compare(self.queue, ReconcileWordPress()))
        self.assertIn("Missing from WordPress: 1", text)
        self.assertIn(f"{urn} (WordPress ID 41)", text)
        self.assertIn("fetch <urn>", text)
        self.assertIn("Finished imports the queue does not know: 0", text)

    def test_command_prints_json_and_exits_zero_even_with_differences(self):
        urn = "urn:li:share:1000000000000000051"
        self.imported(urn, 51)
        environment = {"MIRROR_STATE_DIR": str(self.root), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch("linkedin_mirror.__main__.configured_wordpress", return_value=ReconcileWordPress()),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "reconcile", "--json"]),
            redirect_stdout(StringIO()) as out,
        ):
            self.assertEqual(main(), 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["counts"]["missing"], 1)
        self.assertEqual(payload["missing"], [{"urn": urn, "wp_id": 51}])

    def test_command_exits_non_zero_when_wordpress_cannot_be_asked(self):
        self.imported("urn:li:share:1000000000000000061", 61)
        wordpress = ReconcileWordPress()
        wordpress.error = WordPressError("WordPress operation reconcile failed: permission denied")
        environment = {"MIRROR_STATE_DIR": str(self.root), "LINKEDIN_ORGANIZATION_URN": ORG}
        with (
            patch.dict(os.environ, environment, clear=False),
            patch("linkedin_mirror.__main__.configured_wordpress", return_value=wordpress),
            patch.object(sys, "argv", ["linkedin-wordpress-mirror", "reconcile"]),
            redirect_stdout(StringIO()) as out,
            redirect_stderr(StringIO()) as err,
        ):
            self.assertEqual(main(), 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("permission denied", err.getvalue())


if __name__ == "__main__":
    unittest.main()
