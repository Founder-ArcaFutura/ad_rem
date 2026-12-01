"""Read-only stdio relay to the authenticated MCP application for local assistants."""
import argparse
import os
from pathlib import Path

from .mcp_server import build_app
from ad_rem_memory.ontology import MemoryError


def main():
    from httpx import ASGITransport, AsyncClient
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("ad-rem-studio.sqlite"))
    parser.add_argument("--memory-db", type=Path, default=Path("ad-rem-memory.sqlite"))
    parser.add_argument("--workspace", default="local")
    parser.add_argument("--daily-db", type=Path)
    args = parser.parse_args()
    token = os.environ.get("AD_REM_MCP_TOKEN", "")
    relay = FastMCP("Ad Rem read-only relay")

    async def request(method, arguments):
        application = build_app(args.db,args.memory_db,args.workspace,token,daily_db=args.daily_db)
        async with application.session_manager.run(), AsyncClient(
            transport=ASGITransport(app=application),base_url="http://127.0.0.1:8767",trust_env=False,
        ) as session:
            response = await session.post("/mcp",headers={
                "Authorization":"Bearer "+token,"Accept":"application/json, text/event-stream",
            },json={"jsonrpc":"2.0","id":1,"method":"tools/call",
                    "params":{"name":method,"arguments":arguments}})
            response.raise_for_status()
            value = response.json()["result"]
            if value.get("isError"):
                raise MemoryError("The authenticated MCP application could not complete the request")
            if value.get("structuredContent"):
                return value["structuredContent"]
            import json
            parts = [json.loads(item["text"]) for item in value["content"] if item["type"] == "text"]
            return parts[0] if len(parts) == 1 else {"items":parts}

    @relay.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def list_workflows() -> dict:
        """Discover approved workflows and bundled memory recall workflows."""
        return await request("list_workflows", {})

    @relay.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
    async def get_context(request_text: str, workflow: str = "") -> dict:
        """Retrieve task-specific source-cited memory using an optional explicit workflow."""
        return await request("get_context", {"request":request_text,"workflow":workflow})

    if args.daily_db:
        @relay.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        async def list_modules() -> dict:
            """Discover Daily State Brief module manifests."""
            return await request("list_modules", {})

        @relay.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        async def execute_workflow(workflow: str = "daily_state_brief", version: int | None = None) -> dict:
            """Execute the saved read-only pilot workflow."""
            return await request("execute_workflow", {"workflow":workflow,"version":version})

        @relay.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
        async def review_workflow_proposal(graph: dict, base_version: int) -> dict:
            """Validate a graph proposal for review without publishing it."""
            return await request("review_workflow_proposal", {"graph":graph,"base_version":base_version})

    if not token or len(token) < 32:
        parser.exit(1, "Set AD_REM_MCP_TOKEN before starting the relay.\n")
    relay.run(transport="stdio")


if __name__ == "__main__":
    main()
