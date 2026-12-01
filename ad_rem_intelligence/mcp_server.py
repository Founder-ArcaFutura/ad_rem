"""Authenticated local MCP access to the same workflow and memory services."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hmac import compare_digest
import json
import os
from pathlib import Path
import sqlite3

from ad_rem_memory.modules import install as install_memory
from ad_rem_daily.modules import install as install_daily
from ad_rem_daily.__main__ import WORKFLOW as DAILY_WORKFLOW
from types import SimpleNamespace
from ad_rem_memory.ontology import MemoryError
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.catalogue import install as install_catalogue
from ad_rem_workflows.core import ValidationError, capabilities, run
from ad_rem_workflows.research_extension import install as install_research
from ad_rem_workflows.service import WorkflowService
from .providers import registry as providers, select_intent
from .runtime import bind_workspace, intelligence


TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates"
BUNDLED_RECALL = ("memory_briefing", "memory_research", "memory_semantic")


def build_app(database, memory_path, workspace, token, *, allow_ingest=False, allow_proposals=False, daily_db=None):
    if not token or len(token) < 32 or not token.isascii() or any(char.isspace() for char in token):
        raise MemoryError("Configure a strong ASCII MCP bearer token of at least 32 characters")
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from starlette.responses import JSONResponse
    modules = make_registry()
    install_catalogue(modules)
    install_research(modules)
    install_memory(modules)
    if daily_db:
        install_daily(modules)
    models = providers()
    server = FastMCP("Ad Rem", stateless_http=True, json_response=True)
    auth = ("Bearer " + token).encode("ascii")

    def workflow_db():
        if daily_db:
            uri = Path(database).resolve().as_uri() + "?mode=ro"
            return sqlite3.connect(uri,uri=True)
        return sqlite3.connect(database)

    def workflow_service(db):
        return WorkflowService(db,modules,initialize=not daily_db)

    with closing(workflow_db()) as db:
        if daily_db:
            bound = db.execute("SELECT workspace FROM workflow_workspace WHERE slot=1").fetchone()
            if not bound or bound[0] != workspace:
                raise MemoryError("Pilot workflow database belongs to another workspace")
        else:
            bind_workspace(db,workspace)

    if daily_db and (allow_ingest or allow_proposals):
        raise MemoryError("Daily pilot MCP is read-only")

    def daily_graph(service, workflow, version):
        if workflow != DAILY_WORKFLOW:
            raise ValidationError("This pilot only exposes Daily State Brief")
        pinned = version or service.latest_version(workflow)
        graph = service.graph(workflow,pinned)
        if set(capabilities(modules,graph)) != {"daily.read"}:
            raise ValidationError("This workflow is outside the Daily State Brief pilot")
        if graph.get("outputs") != {"brief":["assemble","brief"]} or graph["nodes"].get("assemble",{}).get("module") != ["daily.assemble",1]:
            raise ValidationError("The pilot may emit only the assembled Daily State Brief")
        return pinned,graph

    def daily_context(workflow, version):
        with closing(workflow_db()) as db:
            service = workflow_service(db)
            pinned,graph = daily_graph(service,workflow,version)
            outcome = run(modules,graph,grants=("daily.read",),context=SimpleNamespace(daily_db=daily_db))
        return {"workflow":workflow,"version":pinned,"status":outcome["status"],
                "brief":outcome["outputs"].get("brief"),
                "trace":[{key:step[key] for key in ("node","module","status","error") if key in step}
                         for step in outcome["trace"]]}

    if daily_db:
        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        def list_modules() -> list[dict]:
            """Discover the module manifests available to the Daily State Brief pilot."""
            return [item for item in modules.catalog() if item["id"].startswith("daily.")]

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        def execute_workflow(workflow: str = "daily_state_brief", version: int | None = None) -> dict:
            """Run the approved read-only Daily State Brief workflow."""
            return daily_context(workflow,version)

        @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        def review_workflow_proposal(graph: dict, base_version: int) -> dict:
            """Validate and return a reviewable Daily State Brief proposal. No version is saved."""
            if any(not isinstance(node,dict) or not node.get("module") or
                   not str(node["module"][0]).startswith("daily.")
                   for node in graph.get("nodes",{}).values()):
                raise ValidationError("Proposals may only use Daily State Brief modules")
            with closing(workflow_db()) as db:
                return workflow_service(db).propose(DAILY_WORKFLOW,graph,base_version=base_version)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def list_workflows() -> dict:
        """Discover approved workflows and bundled memory recall workflows."""
        with closing(workflow_db()) as db:
            workflow_service(db)
            rows = db.execute("SELECT workflow, MAX(version) FROM workflow_versions GROUP BY workflow").fetchall()
        if daily_db:
            return {"approved":[{"name":name,"version":version} for name,version in rows if name==DAILY_WORKFLOW]}
        return {"bundled": list(BUNDLED_RECALL), "approved": [
            {"name": name, "version": version} for name, version in rows
        ]}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def get_context(request: str, workflow: str = "", version: int | None = None) -> dict:
        """Retrieve source-cited memory. Select a workflow explicitly if the request is ambiguous."""
        if daily_db:
            return daily_context(workflow or DAILY_WORKFLOW,version)
        with closing(workflow_db()) as db:
            service = WorkflowService(db, modules)
            approved = [row[0] for row in db.execute("SELECT DISTINCT workflow FROM workflow_versions")]
            selection = select_intent(request, list(dict.fromkeys([*BUNDLED_RECALL, *approved])), workflow or None)
            if selection["status"] != "selected":
                return selection
            chosen = selection["workflow"]
            if version is None and chosen in BUNDLED_RECALL:
                graph = json.loads((TEMPLATE_DIR / f"{chosen}.json").read_text(encoding="utf-8"))
                if chosen in ("memory_research", "memory_semantic"):
                    graph["nodes"]["intent"]["config"]["query"] = request
                    graph["nodes"]["intent"]["config"]["kind"] = ""
            else:
                graph = service.graph(chosen, version or service.latest_version(chosen))
            if capabilities(modules, graph) - {"memory.recall"}:
                raise ValidationError("This MCP tool can execute approved read-only recall graphs")
            with intelligence(db, memory_path, workspace, grants=("memory.recall",),
                              provider_registry=models) as context:
                outcome = run(modules, graph, grants=("memory.recall",), context=context)
        return {"selection": selection, **outcome}

    if allow_proposals:
        @server.tool()
        def propose_workflow(workflow: str, graph: dict, base_version: int = 0) -> dict:
            """Validate and queue a draft for Studio review. The proposal does not publish a workflow."""
            with closing(workflow_db()) as db:
                service = WorkflowService(db, modules)
                return service.queue_proposal(workflow, graph, base_version=base_version)

    if allow_ingest:
        @server.tool()
        def submit_information(source_id: str, text: str, source_ref: str, occurred_at: str = "") -> dict:
            """Stage evidence in the assistant inbox. A human must review before persistence."""
            now = datetime.now(timezone.utc).isoformat()
            with closing(sqlite3.connect(database)) as db, intelligence(
                db, memory_path, workspace, grants=("memory.stage",), provider_registry=models,
            ) as context:
                items = context.memory.repository.import_batch(context.memory.authority, "assistant", [{
                    "source_id":source_id,"text":text,"source_ref":source_ref,"occurred_at":occurred_at,
                }])
            return {"items":items,"next":"Run memory formation and approve the resulting packet in Studio."}

    app = server.streamable_http_app()

    async def authenticated(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            if not compare_digest(headers.get(b"authorization", b""), auth):
                await JSONResponse({"error":"Bearer authentication required"}, status_code=401,
                                   headers={"WWW-Authenticate":"Bearer"})(scope,receive,send)
                return
        await app(scope, receive, send)
    authenticated.session_manager = server.session_manager
    return authenticated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("ad-rem-studio.sqlite"))
    parser.add_argument("--memory-db", type=Path, default=Path("ad-rem-memory.sqlite"))
    parser.add_argument("--workspace", default="local")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--allow-ingest", action="store_true")
    parser.add_argument("--allow-proposals", action="store_true")
    parser.add_argument("--daily-db", type=Path)
    args = parser.parse_args()
    import uvicorn
    try:
        app = build_app(args.db,args.memory_db,args.workspace,os.environ.get("AD_REM_MCP_TOKEN"),
                        allow_ingest=args.allow_ingest,allow_proposals=args.allow_proposals,daily_db=args.daily_db)
    except MemoryError as exc:
        parser.exit(1, f"{exc}\n")
    uvicorn.run(app,host="127.0.0.1",port=args.port,access_log=False,proxy_headers=False)


if __name__ == "__main__":
    main()
