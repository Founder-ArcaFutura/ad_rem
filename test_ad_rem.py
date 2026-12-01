import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from ad_rem import Action, BOARDY, BOARDY_REVIEW, Decision, Store, WorkflowError, replay


class ReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store = Store(self.db)

    def test_replay_preserves_provenance_and_deduplicates(self):
        result = replay(self.store)
        self.assertFalse(result["ned_duplicate_inserted"])
        self.assertEqual(result["boardy_retry"]["status"], "already_applied")
        self.assertEqual(result["boardy_before"]["pending_evidence"][0]["source_ref"], BOARDY.source_ref)
        self.assertEqual(result["boardy_after"]["open_commitments"][0]["source_ref"], BOARDY.source_ref)
        self.assertEqual(result["boardy_after"]["pending_evidence"], [])
        self.assertEqual(len(result["aws_context"]["open_commitments"]), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 3)

    def test_gap_or_missing_disposition_leaves_checkpoint_unchanged(self):
        self.store.intake(BOARDY)
        self.store.intake(replace(BOARDY, source_id="position-three", position=3))
        for end, decisions in [
            (1, []),
            (3, [BOARDY_REVIEW, Decision("position-three", Action.REVIEWED)]),
        ]:
            with self.assertRaises(WorkflowError):
                self.store.apply("Boardy", "mail", after=0, through=end, decisions=decisions)
        context = self.store.get_front_context("Boardy")
        self.assertEqual(context["checkpoints"], [])
        self.assertEqual(len(context["pending_evidence"]), 2)

    def test_failure_before_commit_rolls_back_events_and_checkpoint(self):
        self.store.intake(BOARDY)
        self.db.execute("""
            CREATE TRIGGER interrupt_batch BEFORE INSERT ON batches
            BEGIN SELECT RAISE(ABORT, 'interrupted before commit'); END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted before commit"):
            self.store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
        context = self.store.get_front_context("Boardy")
        self.assertEqual(context["checkpoints"], [])
        self.assertEqual(context["open_commitments"], [])
        self.assertEqual(len(context["pending_evidence"]), 1)
        self.db.execute("DROP TRIGGER interrupt_batch")
        self.store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
        self.assertEqual(self.store.get_front_context("Boardy")["checkpoints"][0]["position"], 1)

    def test_retry_after_commit_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            with closing(sqlite3.connect(path)) as db:
                store = Store(db)
                store.intake(BOARDY)
                store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])

            with closing(sqlite3.connect(path)) as db:
                store = Store(db)
                receipt = store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
                self.assertEqual(receipt["status"], "already_applied")
                self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
                with self.assertRaisesRegex(WorkflowError, "different decisions"):
                    store.apply("Boardy", "mail", after=0, through=1, decisions=[
                        Decision("boardy-intro", Action.REVIEWED),
                    ])

    def test_front_isolation_and_closed_commitment(self):
        self.store.intake(BOARDY)
        with self.assertRaisesRegex(WorkflowError, "different details"):
            self.store.intake(replace(BOARDY, summary="A different report."))
        other = replace(BOARDY, front="Other")
        self.store.intake(other)
        self.store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
        self.assertEqual(len(self.store.get_front_context("Other")["pending_evidence"]), 1)
        self.store.intake(replace(BOARDY, position=2, source_id="done"))
        self.store.apply("Boardy", "mail", after=1, through=2, decisions=[
            Decision("done", Action.CLOSE, BOARDY_REVIEW.commitment),
        ])
        self.assertEqual(self.store.get_front_context("Boardy")["open_commitments"], [])
        self.assertEqual(self.db.execute("SELECT count(*) FROM events").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
