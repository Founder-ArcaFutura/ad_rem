from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ad_rem_daily.snapshot import import_snapshot
from ad_rem_segments.__main__ import registry
from ad_rem_segments.processors import LocalAnalysis
from ad_rem_segments.runtime import SegmentRuntime
from ad_rem_segments.storage import SegmentStore
from ad_rem_workflows.core import run
from test_daily import snapshot


class SegmentFixture:
    def setUp(self):
        temporary = TemporaryDirectory()
        self.temp = temporary
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.pilot = root/"pilot.sqlite"
        import_snapshot(self.pilot,snapshot())
        self.store = SegmentStore(root/"segments.sqlite","test")
        self.store.configure([
            {"id":"open","members":["front:open front","front:meeting"],"page_members":1,
             "dependencies":[{"from":"front:open front","to":"front:pending","reason":"Shared delivery gate"}]},
            {"id":"pending","members":["front:pending","front:closed front","front:unknown alias","front:open front"]},
        ])
        self.registry = registry()
        self.grants = frozenset({"daily.read","segments.run"})
        self.graph = json.loads((Path(__file__).parent/"templates/daily_state_brief_segmented.json").read_text())
        self.graph["nodes"]["catalogue"]["config"]["as_of"] = "2026-12-01"

class SegmentTest(SegmentFixture, unittest.TestCase):
    def execute(self, *, interruption=None, graph=None):
        context = SimpleNamespace(daily_db=self.pilot,segments=SegmentRuntime(
            self.store,self.registry,self.grants,LocalAnalysis(),interruption))
        return run(self.registry,graph or self.graph,grants=self.grants,context=context)

    def test_overlap_deduplicates_canonical_results_and_reports_dependency(self):
        outcome = self.execute()
        brief = outcome["outputs"]["brief"]
        self.assertTrue(brief["segmented"]["complete"])
        self.assertEqual(len(brief["fronts"]),4)
        self.assertEqual([item["task_id"] for item in brief["outstanding_commitments"]],["T1"])
        self.assertEqual(brief["segmented"]["cross_domain_dependencies"][0]["status"],"declared")
        self.assertEqual(brief["omissions"]["history"]["terminal_front_without_verified_dependency"],1)
        self.assertEqual(brief["omissions"]["history"]["unresolved_front_identity_or_state"],1)
        self.assertEqual(len(outcome["outputs"]["synthesis"]["open_commitments"]),1)

    def test_subset_reports_uncovered_members(self):
        self.graph["nodes"]["plan"]["config"]["domains"] = "open"
        brief = self.execute()["outputs"]["brief"]
        self.assertFalse(brief["segmented"]["complete"])
        self.assertIn("front:pending",brief["segmented"]["omitted_members"])

    def test_retry_reuses_successes_and_isolated_workspace_sees_no_domains(self):
        first = self.execute()["outputs"]["brief"]
        second = self.execute()["outputs"]["brief"]
        self.assertEqual({item["status"] for item in second["segmented"]["stages"]},{"reused"})
        self.assertEqual(first["segmented"]["plan_id"],second["segmented"]["plan_id"])
        self.assertEqual(SegmentStore(self.store.path,"another").domains(),[])

    def test_reclaimed_lease_fences_old_worker(self):
        first = self.store.claim("proof","item",0)
        second = self.store.claim("proof","item",300)
        self.assertFalse(self.store.finish("proof","item",first[1],"complete",{"stale":True}))
        self.assertTrue(self.store.finish("proof","item",second[1],"complete",{"survived":True}))
        self.assertEqual(self.store.claim("proof","item",300)[1],{"survived":True})
        self.assertEqual([row["status"] for row in self.store.attempts("proof")],["interrupted","complete"])

    def test_oversized_page_is_partial_instead_of_truncating(self):
        self.graph["nodes"]["plan"]["config"]["max_context_bytes"] = 20
        result = self.execute()
        self.assertFalse(result["outputs"]["brief"]["segmented"]["complete"])
        entries = next(step["result"]["stages"]["items"] for step in result["trace"] if step["node"]=="stages")
        self.assertTrue(any(row["status"]=="failed" for row in entries))
        self.assertTrue(any("context boundary" in step.get("error","") for row in entries
                            for step in row.get("trace",())))

    def test_parallel_execution_preserves_projection(self):
        self.graph["nodes"]["stages"]["config"].update(concurrency=3,run_scope="parallel")
        parallel = self.execute()["outputs"]["brief"]
        self.assertTrue(parallel["segmented"]["complete"])
        self.assertEqual(len(parallel["fronts"]),4)

from contextlib import ExitStack, closing
from http.client import HTTPConnection
from threading import Thread

from ad_rem_workflows.studio_server import create_server


class SegmentStudioTest(SegmentFixture, unittest.TestCase):
    def test_studio_discovers_and_previews_without_writing_checkpoints(self):
        workflow_db = Path(self.temp.name)/"studio.sqlite"
        before = self.store.path.read_bytes()
        with create_server(workflow_db,daily_db=self.pilot,segments_db=self.store.path,memory_workspace="test") as server, ExitStack() as cleanup:
            worker = Thread(target=server.serve_forever,daemon=True)
            worker.start()
            cleanup.callback(worker.join,2)
            cleanup.callback(server.shutdown)
            origin = f"http://127.0.0.1:{server.server_port}"
            with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=5)) as client:
                client.request("GET","/api/catalog")
                listed = json.loads(client.getresponse().read())
            ids = {item["id"] for item in listed}
            self.assertTrue({"domains.plan","workflows.invoke","workflows.iterate","daily.segment_worker"}.issubset(ids))
            with closing(HTTPConnection("127.0.0.1",server.server_port,timeout=10)) as client:
                client.request("POST","/api/preview",body=json.dumps({"graph":self.graph}),
                               headers={"Origin":origin,"Content-Type":"application/json"})
                response = client.getresponse()
                data = json.loads(response.read())
            self.assertEqual(response.status,200,data)
            self.assertTrue(data["outputs"]["brief"]["segmented"]["complete"])
        self.assertEqual(self.store.path.read_bytes(),before)
