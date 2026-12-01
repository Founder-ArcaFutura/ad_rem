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


def build_app(database, memory_path, workspace, token, *, allow_ingest=False, allow_proposals=False):
    if not token or len(token) < 32 or not token.isascii() or any(char.isspace() for char in token):
        raise MemoryError("Configure a strong ASCII MCP bearer token of at least 32 characters")
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations
    from starlette.responses import JSONResponse
    modules = make_registry()
    install_catalogue(modules)
    install_research(modules)
    install_memory(modules)
    models = providers()
    server = FastMCP("Ad Rem", stateless_http=True, json_response=True)
    auth = ("Bearer " + token).encode("ascii")
    with closing(sqlite3.connect(database)) as db:
        bind_workspace(db,workspace)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def list_workflows() -> dict:
        """Discover approved workflows and bundled memory recall workflows."""
        with closing(sqlite3.connect(database)) as db:
            WorkflowService(db, modules)
            rows = db.execute("SELECT workflow, MAX(version) FROM workflow_versions GROUP BY workflow").fetchall()
        return {"bundled": list(BUNDLED_RECALL), "approved": [
            {"name": name, "version": version} for name, version in rows
        ]}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    def get_context(request: str, workflow: str = "", version: int | None = None) -> dict:
        """Retrieve source-cited memory. Select a workflow explicitly if the request is ambiguous."""
        with closing(sqlite3.connect(database)) as db:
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
            with closing(sqlite3.connect(database)) as db:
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
    args = parser.parse_args()
    import uvicorn
    try:
        app = build_app(args.db,args.memory_db,args.workspace,os.environ.get("AD_REM_MCP_TOKEN"),
                        allow_ingest=args.allow_ingest,allow_proposals=args.allow_proposals)
    except MemoryError as exc:
        parser.exit(1, f"{exc}\n")
    uvicorn.run(app,host="127.0.0.1",port=args.port,access_log=False,proxy_headers=False)


if __name__ == "__main__":
    main()
