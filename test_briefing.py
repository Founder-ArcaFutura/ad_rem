import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ad_rem import WorkflowError
from briefing import (
    Briefing, Node, VersionConflict, connect, get_source, get_workflow, initialize,
    run_briefing, save_workflow,
)


class BriefingTest(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        initialize(self.db)

    def test_preview_filters_activity_without_removing_older_open_commitment(self):
        workflow = get_workflow(self.db)
        original = run_briefing(self.db, workflow)
        preview = run_briefing(self.db, Briefing(workflow.version, 2))
        self.assertEqual([row["front"] for row in original[Node.RECENT]], ["Boardy", "NED Assurance"])
        self.assertEqual([row["front"] for row in preview[Node.RECENT]], ["Boardy"])
        self.assertEqual(preview[Node.OPEN], original[Node.OPEN])
        aws = next(row for row in preview[Node.OPEN] if row["front"] == "AWS")
        self.assertIn("open", aws["reason"])
        self.assertEqual(get_source(self.db, aws["evidence_id"])["source_ref"], aws["source_ref"])
        self.assertEqual([step["count"] for step in preview["trace"]], [2, 1, 3])
        self.assertEqual(get_workflow(self.db), workflow)

    def test_saved_version_survives_restart_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "briefing.sqlite"
            with closing(connect(path)) as db:
                initialize(db)
                self.assertEqual(save_workflow(db, Briefing(1, 2)), Briefing(2, 2))
                self.assertEqual(save_workflow(db, Briefing(2, 2)), Briefing(2, 2))
                with self.assertRaises(VersionConflict):
                    save_workflow(db, Briefing(1, 3))
            with closing(connect(path)) as db:
                initialize(db)
                self.assertEqual(get_workflow(db), Briefing(2, 2))
                definitions = db.execute(
                    "SELECT version, definition FROM briefing_workflow_versions ORDER BY version"
                ).fetchall()
                self.assertEqual([Briefing.from_definition(*row).recent_days for row in definitions], [7, 2])

    def test_invalid_workflow_rejected(self):
        with self.assertRaises(WorkflowError):
            Briefing(1, 0)
        with self.assertRaises(WorkflowError):
            Briefing(1, 7, (Node.RECENT, Node.ASSEMBLE))


if __name__ == "__main__":
    unittest.main()
