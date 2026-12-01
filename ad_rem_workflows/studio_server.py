"""Loopback-only studio and JSON service for trusted local use."""
import argparse
from base64 import b64decode
from contextlib import ExitStack, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import mimetypes
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ad_rem_intelligence.connectors import registry as connector_registry
from ad_rem_intelligence.providers import ProviderSettings, registry as provider_registry, select_intent
from ad_rem_intelligence.runtime import bind_workspace, intelligence
from ad_rem_memory.application import READ_GRANTS, RUN_GRANTS, local_memory
from ad_rem_memory.modules import install as install_memory
from ad_rem_daily.modules import install as install_daily
from ad_rem_segments.daily_adapter import install as install_segmented_daily
from ad_rem_segments.processors import LocalAnalysis
from ad_rem_segments.runtime import SegmentRuntime, install as install_segments
from ad_rem_segments.storage import SegmentStore
from ad_rem_memory.ontology import MemoryError
from .builtins import make_registry
from .catalogue import install as install_catalogue
from .core import ValidationError, run, validate
from .research_extension import install as install_research
from .service import WorkflowService


ROOT = Path(__file__).resolve().parent.parent
FIXTURE_GRANTS = frozenset({"memory.read"})


class Handler(BaseHTTPRequestHandler):
    def send_payload(self, payload, status=200, content_type="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, data, status=200):
        self.send_payload(json.dumps(data).encode("utf-8"), status)

    def allowed(self, write=False):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get("Host") != host or (write and self.headers.get("Origin") != f"http://{host}"):
            self.send_json({"error": "Use the local studio origin."}, 403)
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        route = urlsplit(self.path).path
        try:
            if route.startswith("/api/"):
                with closing(sqlite3.connect(self.server.database)) as db:
                    self.send_json(self.read_api(WorkflowService(db, self.server.registry), route))
                return
            relative = "index.html" if route == "/" else route.lstrip("/")
            path = (self.server.assets / relative).resolve()
            if not path.is_relative_to(self.server.assets) or not path.is_file():
                self.send_json({"error": "Studio asset missing. Build the studio first."}, 404)
                return
            self.send_payload(path.read_bytes(), content_type=mimetypes.guess_type(path)[0] or "application/octet-stream")
        except (KeyError, ValidationError):
            self.send_json({"error": "Resource not found."}, 404)

    def read_api(self, service, route):
        if route == "/api/providers":
            profile = ProviderSettings(service.db,self.server.memory_workspace,self.server.providers)
            return {"catalog":profile.providers.catalog(),"active":profile.active()}
        if route == "/api/connectors":
            return self.server.connectors.catalog()
        if route == "/api/proposals/pending":
            return service.pending_proposals()
        if route == "/api/catalog":
            return service.catalog()
        if route == "/api/templates":
            return self.server.templates
        if route == "/api/workflows":
            rows = service.db.execute(
                "SELECT workflow, MAX(version) FROM workflow_versions GROUP BY workflow ORDER BY workflow"
            )
            return [{"name": name, "version": version} for name, version in rows]
        match = re.fullmatch(r"/api/workflows/([A-Za-z0-9_-]+)/([0-9]+)", route)
        if match:
            return service.graph(match[1], int(match[2]))
        match = re.fullmatch(r"/api/runs/([0-9a-f]{32})", route)
        if match:
            return service.get_run(match[1])
        raise KeyError(route)

    def do_POST(self):
        if not self.allowed(write=True):
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json({"error": "Expected JSON."}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            maximum = 12_582_912 if self.path == "/api/import" else 1_048_576
            if not 0 < length <= maximum:
                self.send_json({"error": "Invalid request size."}, 413)
                return
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValidationError("Expected a JSON object")
            with closing(sqlite3.connect(self.server.database)) as db:
                self.send_json(self.write_api(WorkflowService(db, self.server.registry), self.path, data))
        except (ValidationError, MemoryError) as exc:
            self.send_json({"error": str(exc)}, 422)
        except (KeyError, TypeError, ValueError):
            self.send_json({"error": "Invalid workflow request."}, 400)
        except sqlite3.Error:
            self.send_json({"error": "Workflow storage is unavailable."}, 503)

    def write_api(self, service, route, data):
        if route in ("/api/providers/test", "/api/providers/save"):
            profile = ProviderSettings(service.db,self.server.memory_workspace,self.server.providers)
            args = (data["provider"],data.get("settings",{}),data.get("credential"))
            if route.endswith("/test"):
                return profile.test(*args)
            profile.save(*args)
            return profile.active()
        if route == "/api/intent":
            return select_intent(data.get("request",""), ["memory_briefing","memory_research"],
                                 data.get("workflow") or None)
        if route in ("/api/import","/api/memory","/api/memory/review"):
            with self.memory_context(service.db, {"memory.recall","memory.stage","memory.review"}) as context:
                memory = context.memory
                if route == "/api/import":
                    rows = self.server.connectors.parse(data["connector"],data["name"],
                                                        b64decode(data["content"],validate=True),data["occurred_at"])
                    return {"items":memory.repository.import_batch(memory.authority,"imports",rows)}
                if route == "/api/memory/review":
                    if data.get("reviewed") is not True:
                        raise ValidationError("Explicit evidence review is required")
                    return {"approval":memory.repository.review(memory.authority,data["packet"])}
                records = memory.repository.records(memory.authority,known_at=data.get("known_at"),
                                                    valid_at=data.get("valid_at"))
                kind, identifier = data.get("kind"), data.get("id")
                selected = [row for row in records if (not kind or row["kind"] == kind)
                            and (not identifier or row["id"] == identifier)]
                offset = data.get("offset",0)
                if type(offset) is not int or offset < 0:
                    raise ValidationError("Invalid record offset")
                return {"records":selected[offset:offset+100],"total":len(selected)}
        if route == "/api/validate":
            return {"order": validate(service.registry, data["graph"])}
        if route == "/api/proposals":
            workflow, base = identity(data)
            return service.propose(workflow, data["graph"], base_version=base)
        if route == "/api/approve":
            workflow, base = identity(data)
            if data.get("approved") is not True:
                raise ValidationError("Explicit approval is required")
            return {"name": workflow, "version": service.approve(
                workflow, data["graph"], base_version=base, digest=data["digest"],
                operator="local-studio", grants=FIXTURE_GRANTS | RUN_GRANTS | self.server.daily_grants,
            )}
        if route in ("/api/preview", "/api/runs"):
            preview = route == "/api/preview"
            grants = (READ_GRANTS if preview else RUN_GRANTS) | self.server.memory_provider_grants | self.server.daily_grants
            with self.memory_context(service.db,grants) as context, ExitStack() as cleanup:
                context.daily_db = self.server.daily_db
                if self.server.segments_db:
                    store = SegmentStore(self.server.segments_db,self.server.memory_workspace)
                    if preview:
                        scratch = cleanup.enter_context(TemporaryDirectory())
                        ephemeral = SegmentStore(Path(scratch)/"preview.sqlite",store.workspace)
                        ephemeral.configure(store.domains())
                        store = ephemeral
                    context.segments = SegmentRuntime(store,self.server.registry,
                                                      frozenset(grants),LocalAnalysis())
                if preview:
                    return run(service.registry, data["graph"], grants=FIXTURE_GRANTS | grants, context=context)
                workflow, version = identity(data, version_key="version")
                live_result = []
                run_id = service.execute(
                    workflow, version, grants=FIXTURE_GRANTS | grants, context=context,
                    allowed_effects=("memory.persist",), on_result=live_result.append,
                )
                return {"id": run_id, **service.get_run(run_id), "result": live_result[0]}
        raise ValidationError("Unknown API operation")


    def memory_context(self, db, grants):
        if self.server.memory_classifier is not None or self.server.memory_strategies is not None:
            return local_memory(self.server.memory_database,self.server.memory_workspace,grants=grants,
                                classifier=self.server.memory_classifier,strategies=self.server.memory_strategies,
                                retention_days=self.server.retention_days)
        return intelligence(db,self.server.memory_database,self.server.memory_workspace,grants=grants,
                            provider_registry=self.server.providers,retention_days=self.server.retention_days)


def identity(data, version_key="base_version"):
    name, version = data["workflow"], data[version_key]
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name):
        raise ValidationError("Use a workflow name containing letters, numbers, hyphens or underscores")
    if type(version) is not int or version < 0:
        raise ValidationError("A nonnegative workflow version is required")
    return name, version


def create_server(database, port=0, plugins=(), *, memory_database=None, memory_workspace="local",
                  memory_classifier=None, memory_strategies=None, memory_provider_grants=(),
                  providers=None, connectors=None, retention_days=None, daily_db=None, segments_db=None):
    registry = make_registry()
    install_catalogue(registry)
    install_memory(registry)
    install_daily(registry)
    install_segments(registry)
    install_segmented_daily(registry)
    install_research(registry)
    for plugin in plugins:
        import_module(plugin).install(registry)
    with closing(sqlite3.connect(database)) as db:
        bind_workspace(db,memory_workspace)
        WorkflowService(db, registry)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.registry = registry
    server.database = database
    server.memory_database = memory_database or Path(database).with_suffix(".memory.sqlite")
    server.memory_workspace = memory_workspace
    server.daily_db = daily_db
    server.daily_grants = frozenset({"daily.read"}) if daily_db else frozenset()
    server.segments_db = segments_db
    if segments_db:
        server.daily_grants |= {"segments.run"}
    server.providers = providers or provider_registry()
    server.connectors = connectors or connector_registry()
    server.retention_days = retention_days
    server.memory_classifier = memory_classifier
    server.memory_strategies = memory_strategies
    server.memory_provider_grants = frozenset(memory_provider_grants) & {"memory.remote_classify", "memory.semantic"}
    server.assets = (ROOT / "studio" / "dist").resolve()
    server.templates = [
        {"name": path.stem, "title": path.stem.replace("_", " ").title(),
         "graph": json.loads(path.read_text(encoding="utf-8"))}
        for path in sorted((ROOT / "templates").glob("*.json"))
    ]
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--db", type=Path, default=Path("ad-rem-studio.sqlite"))
    parser.add_argument("--plugin", action="append", default=[], help="Trusted installed Python module with install(registry)")
    parser.add_argument("--memory-db", type=Path, default=Path("ad-rem-memory.sqlite"))
    parser.add_argument("--workspace", default="local")
    parser.add_argument("--retention-days", type=int)
    parser.add_argument("--daily-db", type=Path)
    parser.add_argument("--segments-db", type=Path)
    args = parser.parse_args()
    with create_server(args.db.resolve(), args.port, args.plugin,
                       memory_database=args.memory_db.resolve(), memory_workspace=args.workspace,
                       retention_days=args.retention_days, daily_db=args.daily_db, segments_db=args.segments_db) as server:
        print(f"Ad Rem Studio: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
