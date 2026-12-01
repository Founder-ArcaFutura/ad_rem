import copy
import json
from pathlib import Path
import sqlite3
import unittest

from ad_rem import Store, replay
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.core import ValidationError, run, validate
from ad_rem_workflows.research_extension import install
from ad_rem_workflows.service import WorkflowService


def template(name):
    return json.loads((Path(__file__).parent / "templates" / f"{name}.json").read_text())


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.registry = make_registry()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store = Store(self.db)
        replay(self.store)

    def execute(self, graph):
        return run(self.registry, graph, grants=("memory.read",), context=self.store)

    def test_distinct_workflows_and_expandable_composite(self):
        briefing = self.execute(template("project_briefing"))
        self.assertEqual(briefing["status"], "completed")
        self.assertEqual(briefing["outputs"]["context"]["records"][0]["source_ref"], "fixture:nov30/aws-case")
        self.assertIn("obligations/retrieve", [row["node"] for row in briefing["trace"]])
        research = template("research_context")
        with self.assertRaisesRegex(ValidationError, "Unknown module"):
            validate(self.registry, research)
        install(self.registry)
        result = self.execute(research)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"]["context"]["source_index"], ["fixture:nov30/boardy-introduction"])
        self.assertTrue(any(item["kind"] == "composite" and item["graph"] for item in self.registry.catalog()))

    def test_ranked_results_cannot_satisfy_exhaustive_input(self):
        graph = template("project_briefing")
        graph["nodes"]["obligations"]["module"] = ["memory.search", 1]
        with self.assertRaisesRegex(ValidationError, "coverage"):
            validate(self.registry, graph)

    def test_empty_skip_and_failure_have_distinct_status(self):
        install(self.registry)
        graph = template("research_context")
        graph["nodes"]["search"]["config"] = {"query": "no matching phrase"}
        result = self.execute(graph)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["outputs"]["context"]["records"], [])
        self.assertEqual(next(row for row in result["trace"] if row["node"] == "sources")["status"], "skipped")
        failed = run(self.registry, graph, grants=("memory.read",), context=None)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("blocked", [row["status"] for row in failed["trace"]])

    def test_approval_matches_exact_proposal_and_run_is_recorded(self):
        service = WorkflowService(self.db, self.registry)
        graph = template("project_briefing")
        proposal = service.propose("briefing", graph, base_version=0)
        changed = copy.deepcopy(graph)
        changed["editor"] = {"scope": [200, 100]}
        approval = {"base_version": 0, "digest": proposal["digest"], "operator": "test"}
        with self.assertRaises(ValidationError):
            service.approve("briefing", changed, **approval, grants=("memory.read",))
        with self.assertRaises(ValidationError):
            service.approve("briefing", graph, **approval)
        version = service.approve("briefing", graph, **approval, grants=("memory.read",))
        with self.assertRaisesRegex(ValidationError, "changed"):
            service.approve("briefing", graph, **approval, grants=("memory.read",))
        run_id = service.execute("briefing", version, grants=("memory.read",), context=self.store)
        self.assertEqual(service.get_run(run_id)["status"], "completed")
        self.assertEqual(self.execute(graph), self.execute(changed))

    def test_cycle_is_rejected(self):
        graph = template("project_briefing")
        graph["nodes"]["scope"] = {
            "module": ["scope.trim", 1], "inputs": {"front": ["scope", "front"]},
        }
        with self.assertRaisesRegex(ValidationError, "cycle"):
            validate(self.registry, graph)


if __name__ == "__main__":
    unittest.main()
