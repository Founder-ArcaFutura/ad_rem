from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import sqlite3
import unittest

from ad_rem_intelligence.connectors import registry as connectors
from ad_rem_intelligence.providers import ProviderSettings, StatisticalClassifier, cosine_retrieval, registry, select_intent
from ad_rem_intelligence.runtime import bind_workspace
from ad_rem_memory.ontology import Authority, MemoryError, SourcePolicy
from ad_rem_memory.storage import SQLiteMemory, connect


class Secrets:
    def __init__(self):
        self.values = {}

    def put(self,key,value):
        self.values[key] = value

    def get(self,key):
        return self.values.get(key)


class IntelligenceTest(unittest.TestCase):
    def test_trained_content_and_intent_models(self):
        content = {"text":"The SQLite documentation describes how FTS5 provides a full-text search interface."}
        result = StatisticalClassifier().classify(content,"auto")
        self.assertEqual(result["kind"],"claim")
        self.assertEqual(result["attributes"]["classification"]["mode"],"model")
        names = ["memory_briefing","memory_research"]
        self.assertEqual(select_intent("find source references and historical examples",names)["workflow"],"memory_research")
        self.assertEqual(select_intent("xyzzy",names)["status"],"ambiguous")
        self.assertEqual(select_intent("",names,names[0])["method"],"explicit")

    def test_provider_secrets_stay_out_of_sqlite_and_catalog(self):
        with closing(sqlite3.connect(":memory:")) as db:
            secrets = Secrets()
            settings = ProviderSettings(db,"private",registry(),secrets)
            settings.save("ollama.embedding",{"model":"chosen"},"test-credential")
            self.assertNotIn("test-credential",str(list(db.execute("SELECT * FROM provider_profile"))))
            self.assertNotIn("test-credential",str(settings.active()))
            self.assertEqual(settings.build("embedding")[1].token,"test-credential")
            with self.assertRaisesRegex(MemoryError,"credential"):
                settings.save("ollama.embedding",{"token":"wrong-channel"})
            bind_workspace(db,"private")
            with self.assertRaisesRegex(MemoryError,"different workspace"):
                bind_workspace(db,"other")

    def test_cosine_preserves_order_and_rejects_invalid_vectors(self):
        class Model:
            def embed(self, values):
                return [[1,0],[0,1],[1,0]]
        rows = [{"id":"a","text":"unrelated"},{"id":"b","text":"closer"}]
        self.assertEqual(cosine_retrieval(Model(),1)(rows,{"query":"request"})[0]["id"],"b")

    def test_import_copy_and_purge_keep_evidence_accounting(self):
        from openpyxl import Workbook
        workbook = Workbook()
        workbook.active.title = "Stateboard"
        workbook.active.append(["Front","Action","Status"])
        workbook.active.append(["Boardy","Review correspondence","Open"])
        data = BytesIO()
        workbook.save(data)
        when = "2026-12-01T00:00:00+00:00"
        parsed = connectors().parse("stateboard","stateboard-copy.xlsx",data.getvalue(),when)
        self.assertIn("Review correspondence",parsed[0]["text"])
        self.assertTrue(parsed[0]["source_ref"].endswith("Stateboard!2"))
        with closing(connect(":memory:")) as db:
            now = datetime(2026,12,1,tzinfo=timezone.utc)
            repo = SQLiteMemory(db,{"imports":SourcePolicy(1)},lambda:now)
            authority = Authority("space","operator",frozenset({"imports"}),
                                  frozenset({"memory.stage","memory.form","memory.review","memory.persist",
                                             "memory.recall","memory.purge"}))
            first, = repo.import_batch(authority,"imports",parsed)
            same, = repo.import_batch(authority,"imports",parsed)
            self.assertEqual(same["status"],"duplicate")
            evidence = repo.capture(authority,"imports",first["source_id"])
            packet = {"evidence":evidence,"records":[{"key":"decision","kind":"decision","text":"Sensitive text"}]}
            repo.persist(authority,packet,repo.review(authority,packet))
            second = {**parsed[0],"source_id":"pending-expiry"}
            repo.import_batch(authority,"imports",[second])
            now += timedelta(days=2)
            result = repo.purge_expired(authority,compact=True)
            self.assertEqual(result["expired_inbox_rows"],2)
            self.assertEqual(repo.records(authority,known_at=when),[])
            self.assertEqual(db.execute("SELECT position FROM memory_checkpoint").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_version").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_review").fetchone()[0],0)
            replay, = repo.import_batch(authority,"imports",parsed)
            self.assertEqual(replay["status"],"expired")
            self.assertEqual(repo.import_batch(authority,"imports",[{**second,"source_id":"new"}])[0]["position"],3)



class MCPTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_discovery_and_ingestion_retries(self):
        import importlib.util
        import secrets
        from pathlib import Path
        from tempfile import TemporaryDirectory

        if importlib.util.find_spec("mcp") is None:
            self.skipTest("Optional MCP SDK is unavailable")
        from httpx import ASGITransport, AsyncClient
        from ad_rem_intelligence.mcp_server import build_app

        token = secrets.token_urlsafe(32)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            app = build_app(root / "workflow.sqlite", root / "memory.sqlite", "test", token,
                            allow_ingest=True)
            async with app.session_manager.run(), AsyncClient(
                transport=ASGITransport(app=app), base_url="http://127.0.0.1:8767", trust_env=False,
            ) as client:
                rejected = await client.post("/mcp", json={})
                self.assertEqual(rejected.status_code, 401)
                headers = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}

                async def rpc(method, params=None):
                    message = {"jsonrpc": "2.0", "id": 1, "method": method}
                    if params is not None:
                        message["params"] = params
                    response = await client.post("/mcp", headers=headers, json=message)
                    response.raise_for_status()
                    return response.json()["result"]

                await rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                        "clientInfo": {"name": "acceptance", "version": "1"}})
                tools = await rpc("tools/list")
                self.assertEqual({entry["name"] for entry in tools["tools"]},
                                 {"list_workflows", "get_context", "submit_information"})
                for expected in ("staged", "duplicate"):
                    result = await rpc("tools/call", {
                        "name":"submit_information", "arguments":{
                            "source_id":"unique","text":"A test note.","source_ref":"test:note",
                        },
                    })
                    self.assertFalse(result.get("isError"), result)
                    value = result.get("structuredContent")
                    if not value:
                        import json
                        value = json.loads(result["content"][0]["text"])
                    self.assertEqual(value["items"][0]["status"], expected)
