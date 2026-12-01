"""Use a separate MCP SDK client process boundary against the Daily Brief relay."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check(workflow_db, pilot_db):
    environment = {key:value for key,value in os.environ.items() if key.upper() != "SSLKEYLOGFILE"}
    environment["AD_REM_MCP_TOKEN"] = secrets.token_urlsafe(40)
    process = StdioServerParameters(
        command=sys.executable,
        args=["-B","-m","ad_rem_intelligence.mcp_relay","--db",str(workflow_db.resolve()),
              "--daily-db",str(pilot_db.resolve()),"--workspace","daily-pilot"],
        env=environment,
    )
    async with stdio_client(process) as (receive,send):
        async with ClientSession(receive,send) as client:
            await client.initialize()
            discovered = {tool.name for tool in (await client.list_tools()).tools}
            expected = {"list_workflows","list_modules","get_context","execute_workflow","review_workflow_proposal"}
            assert discovered == expected, discovered

            async def call(name, arguments):
                response = await client.call_tool(name,arguments)
                assert not response.isError, str(response)
                return response.structuredContent or json.loads(response.content[0].text)

            assert (await call("list_workflows",{}))["approved"][0]["name"] == "daily_state_brief"
            manifests = await call("list_modules",{})
            assert "daily.assemble" in json.dumps(manifests)
            bundle = Path(__file__).resolve().parent.parent / "templates/daily_state_brief.json"
            graph = json.loads(bundle.read_text(encoding="utf-8"))
            before = await call("list_workflows",{})
            proposal = await call("review_workflow_proposal",{
                "graph":graph,"base_version":before["approved"][0]["version"],
            })
            assert proposal["permissions"] == ["daily.read"]
            assert before == await call("list_workflows",{})
            a = await call("get_context",{"request_text":"Daily State Brief","workflow":"daily_state_brief"})
            b = await call("execute_workflow",{})
            assert a["status"] == b["status"] == "completed"
            assert a["brief"] == b["brief"]
            assert a["brief"]["outstanding_commitments"]
            assert "snapshot" not in a
            assert all("result" not in step for step in a["trace"])
            print(json.dumps({"transport":"external SDK client -> stdio relay -> bearer-authenticated MCP app",
                              "tools":sorted(discovered),"commitments":len(a["brief"]["outstanding_commitments"]),
                              "same_context":True,"snapshot_id":a["brief"]["snapshot_id"]}))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("workflow_db",type=Path)
    parser.add_argument("pilot_db",type=Path)
    args=parser.parse_args()
    asyncio.run(check(args.workflow_db,args.pilot_db))
