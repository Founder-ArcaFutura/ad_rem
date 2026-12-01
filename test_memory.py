from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ad_rem_memory.application import OPERATOR_GRANTS, local_memory
from ad_rem_memory.information import InformationService, LocalClassifier, RemoteClassifier, SemanticRetriever, default_strategies
from ad_rem_memory.ontology import Authority, MemoryError, SourcePolicy
from ad_rem_memory.storage import MIGRATIONS, SQLiteMemory, connect, migrate
from ad_rem_memory.__main__ import template
from ad_rem_memory.modules import install
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.core import run
from ad_rem_workflows.service import WorkflowService


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.repo = SQLiteMemory(self.db, {"manual": SourcePolicy(2)}, lambda: self.now)
        self.authority = Authority("workspace-a", "reviewer", frozenset({"manual"}), OPERATOR_GRANTS)

    def evidence(self, position):
        return {
            "source": "manual", "source_id": f"obs-{position}", "position": position,
            "source_ref": f"local:notes/{position}", "occurred_at": "2026-11-30T12:00:00Z",
            "text": "Send the observatory proposal.",
        }

    def packet(self, position, records=None):
        evidence = self.evidence(position)
        self.repo.stage(self.authority, evidence)
        return {"evidence": evidence, "records": [] if records is None else records}

    def apply(self, packet):
        return self.repo.persist(self.authority, packet, self.repo.review(self.authority, packet))

    def test_missing_sequence_and_transaction_failure_leave_checkpoint_unadvanced(self):
        second = self.packet(2)
        with self.assertRaisesRegex(MemoryError, "next source queue position"):
            self.apply(second)
        broken = self.packet(1, [{"key": "bad", "kind": "claim", "text": "Unusable",
                                  "links": ["missing-record"]}])
        with self.assertRaisesRegex(MemoryError, "outside"):
            self.apply(broken)
        self.assertEqual(self.repo.records(self.authority), [])
        applied = self.apply({**broken, "records": []})
        self.assertEqual(applied["checkpoint"], 1)
        self.assertEqual(self.apply(second)["checkpoint"], 2)
        self.assertEqual(self.apply(second)["status"], "already_applied")

    def test_review_is_bound_to_exact_packet_and_workspace(self):
        packet = self.packet(1)
        token = self.repo.review(self.authority, packet)
        altered = {**packet, "records": [{"key": "claim", "kind": "claim", "text": "Unreviewed"}]}
        with self.assertRaisesRegex(MemoryError, "exact packet"):
            self.repo.persist(self.authority, altered, token)
        other = Authority("workspace-b", "reviewer", frozenset({"manual"}), OPERATOR_GRANTS)
        with self.assertRaisesRegex(MemoryError, "exact packet"):
            self.repo.persist(other, packet, token)
        denied = Authority("workspace-a", "reader", frozenset(), OPERATOR_GRANTS)
        with self.assertRaisesRegex(MemoryError, "authorized"):
            self.repo.persist(denied, packet, token)
        self.repo.persist(self.authority, packet, token)
        self.assertEqual(self.repo.records(other), [])
        self.assertEqual(self.repo.records(denied), [])

    def test_bitemporal_correction_and_current_retention(self):
        claim = {"key": "statement", "kind": "claim", "text": "Original"}
        first = self.apply(self.packet(1, [claim]))
        before = self.now.isoformat()
        self.now += timedelta(hours=1)
        corrected = {**claim, "text": "Corrected", "supersedes": first["record_ids"][0],
                     "expected_revision": 1, "valid_from": "2026-12-01T00:00:00Z"}
        self.assertEqual(self.apply(self.packet(2, [corrected]))["record_ids"], first["record_ids"])
        history = self.repo.records(self.authority, known_at=before)
        self.assertIn("Original", [row["text"] for row in history])
        self.assertIn("Corrected", [row["text"] for row in self.repo.records(self.authority)])
        past_validity = self.repo.records(self.authority, valid_at="2026-11-30T13:00:00Z")
        self.assertNotIn("Corrected", [row["text"] for row in past_validity])
        self.now += timedelta(days=3)
        self.assertEqual(self.repo.records(self.authority, known_at=before), [])

    def test_relationship_resolution_and_semantic_scope(self):
        entity = {"key": "person", "kind": "entity", "text": "Research Lead"}
        goal = {"key": "goal", "kind": "goal", "text": "Open the observatory"}
        ids = self.apply(self.packet(1, [entity, goal]))["record_ids"]
        self.apply(self.packet(2, [{
            "key": "link", "kind": "relationship", "text": "Lead owns the goal",
            "attributes": {"predicate": "owns"}, "links": ids,
        }]))
        service = InformationService(self.repo, self.authority, LocalClassifier(), default_strategies())
        related = service.recall("relationship", {"record_id": ids[0]})
        self.assertIn(ids[1], [record["id"] for record in related])
        packet = service.resolve({"records": [{"attributes": {"entity_name": "Research Lead"}}]})
        self.assertEqual(packet["records"][0]["links"], [ids[0]])
        service.authority = Authority("workspace-a", "reviewer", frozenset({"manual"}),
                                      OPERATOR_GRANTS | {"memory.semantic"})
        service.strategies["semantic"] = SemanticRetriever(lambda query, records: ["foreign", ids[1]])
        self.assertEqual([record["id"] for record in service.recall("semantic", {"query": "goal"})], [ids[1]])

    def test_existing_schema_migrates_in_place(self):
        import sqlite3

        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA application_id = 1094996557")
            for sql in MIGRATIONS[0]:
                db.execute(sql)
            db.execute("PRAGMA user_version = 1")
            db.execute("INSERT INTO memory_checkpoint VALUES ('test', 'manual', 3)")
            db.commit()
            migrate(db)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS))
            self.assertEqual(db.execute("SELECT position FROM memory_checkpoint").fetchone()[0], 3)

    def test_remote_classification_requires_egress_permission(self):
        captured = self.evidence(1)
        calls = []
        provider = RemoteClassifier(lambda data: calls.append(data) or {
            "key": "goal", "kind": "goal", "text": data["text"],
        })
        service = InformationService(self.repo, self.authority, provider, default_strategies())
        with self.assertRaisesRegex(MemoryError, "remote_classify"):
            service.classify(captured, "goal")
        self.assertEqual(calls, [])
        service.authority = Authority("workspace-a", "reviewer", frozenset({"manual"}),
                                      OPERATOR_GRANTS | {"memory.remote_classify"})
        result = service.classify(captured, "goal")
        self.assertEqual(result["records"][0]["kind"], "goal")
        self.assertNotIn("source_ref", calls[0])

    def test_two_recall_graphs_and_redacted_run_history_after_reopening(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "memory.sqlite"
            registry = make_registry()
            install(registry)
            with local_memory(path, grants=OPERATOR_GRANTS) as context:
                memory = context.memory
                evidence = {**self.evidence(1), "source_id": "observatory-note"}
                memory.repository.stage(memory.authority, evidence)
                formation = template("memory_formation")
                formation["nodes"]["classify"]["config"].update(kind="commitment", owner="Research lead")
                packet = run(registry, formation, grants=OPERATOR_GRANTS, context=context)["outputs"]["packet"]
                token = memory.repository.review(memory.authority, packet)
                graph = template("memory_persist")
                graph["nodes"]["persist"]["config"]["approval"] = token
                preview = run(registry, graph, grants=OPERATOR_GRANTS, context=context)
                self.assertEqual(preview["status"], "failed")
                self.assertEqual(memory.repository.records(memory.authority), [])
                result = run(registry, graph, grants=OPERATOR_GRANTS, context=context,
                             allowed_effects=("memory.persist",))
                record_id = result["outputs"]["receipt"]["record_ids"][0]
            with local_memory(path) as context, closing(connect(":memory:")) as workflow_db:
                service = WorkflowService(workflow_db, registry)
                for task, coverage in (("briefing", "exhaustive"), ("research", "ranked")):
                    graph = template(f"memory_{task}")
                    plan = service.propose(task, graph, base_version=0)
                    version = service.approve(task, graph, base_version=0, digest=plan["digest"],
                                              operator="reviewer", grants=OPERATOR_GRANTS)
                    live = []
                    run_id = service.execute(task, version, grants=OPERATOR_GRANTS, context=context,
                                             on_result=live.append)
                    recalled = live[0]["outputs"]["context"]
                    self.assertEqual(recalled["records"][0]["id"], record_id)
                    self.assertEqual(recalled["records"][0]["source_ref"], evidence["source_ref"])
                    self.assertEqual(recalled["coverage"], coverage)
                    self.assertFalse(service.get_run(run_id)["result"]["details_retained"])
                    self.assertNotIn(evidence["text"], str(service.get_run(run_id)))
