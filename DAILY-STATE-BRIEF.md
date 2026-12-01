# Daily State Brief pilot

The pilot uses a read-only extract of selected canonical workbook tabs. Store snapshots, briefing outputs, and the workflow database in an ignored local directory. The workflow is defined in `templates/daily_state_brief.json` and uses registered snapshot, projection, commitment, history, strategy, and assembly modules.

## Run or inspect

From the repository root:

```powershell
python -m ad_rem_daily .adrem-pilot/stateboard-snapshot.json --pilot-db .adrem-pilot/pilot.sqlite --workflow-db .adrem-pilot/workflows.sqlite --output .adrem-pilot --as-of 2026-12-01
python -m ad_rem_workflows.studio_server --daily-db .adrem-pilot/pilot.sqlite --db .adrem-pilot/workflows.sqlite --memory-db .adrem-pilot/memory.sqlite --workspace daily-pilot
```

Studio on loopback lists the saved `daily_state_brief` workflow. The preset briefing date pins acceptance runs to the same calendar day. Modify the date in the workflow when using a newer snapshot. The prior workbook and Activity Log remain independent sources. The snapshot captures displayed values, source labels, and links to original workbook rows. It does not capture complete cell formulas or hyperlink objects.

The generated Markdown is a local, deterministic briefing. The workbook snapshot is the authority for campaign states. A selected history row cannot update current state. Open task owners come from Daily Tasks. Fronts have no dedicated owner column. Unmatched task-to-front names remain unresolved. Schedule dates from the workbook and unverified proposals are shown separately. Gmail, GitHub and Calendar have no live evidence in this packet.

## Local assistant acceptance

```powershell
python -m ad_rem_daily.check_mcp .adrem-pilot/workflows.sqlite .adrem-pilot/pilot.sqlite
```

The SDK client launches a separate relay process. The relay connects to the MCP application using a one-time bearer token in its environment. Discovery, output-only execution, context retrieval, and proposal validation are available. A proposal returns validation and a digest for human review. It does not publish a new workflow version. The pilot profile pins the available workflow and exports only the assembled packet and a redacted trace.

## Private ChatGPT connection

- **Preferred path.** Verify that the intended ChatGPT account and workspace can add a read-only custom MCP server. OpenAI currently documents read/fetch custom MCP access for Pro and broader controls for Business and Enterprise/Edu. Administrative permissions can narrow availability. [ChatGPT custom MCP eligibility](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)
- **Secure MCP Tunnel.** Keep Studio loopback-only. Create or reuse a tunnel associated with the intended ChatGPT workspace and OpenAI Platform organization. Tunnel creation needs Tunnels Read + Manage. Runtime and selection need Read + Use, and a runtime API key. The tunnel client can run a local stdio command or reach loopback HTTP. Keep the tunnel credential and the Ad Rem bearer token in the runtime’s trusted environment. Test app authentication separately from tunnel reachability. [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
- **Alternatives.** A Desktop plugin can use local apps on the device where configured. Saving it does not make those local tools available on web or mobile. A private Site-hosted app is available on a wider range of plans and introduces a hosted app surface. Reaching this local pilot from a Site still requires a supported private connection. [Local and hosted plugins](https://help.openai.com/en/articles/20001256-plugins-in-chatgpt) · [Private services from Sites](https://help.openai.com/en/articles/20001606-connecting-chatgpt-sites-to-private-services-with-tunnels)

To serve the local pilot HTTP MCP endpoint, supply `AD_REM_MCP_TOKEN` using a secret manager or inherited environment and run:

```powershell
python -m ad_rem_intelligence.mcp_server --daily-db .adrem-pilot/pilot.sqlite --db .adrem-pilot/workflows.sqlite --workspace daily-pilot
```

The local MCP endpoint accepts a strong bearer token and binds to loopback. Connecting ChatGPT over a tunnel still requires verified account eligibility and a compatible app authentication setup. No public Studio listener or replacement scheduled task is needed.

## Evaluation

`acceptance.json` scores mechanical parity against snapshot task IDs and front statuses. It includes packet and input sizes and counts history rows that violate the selection rules. It is not a human relevance judgment. The existing December 1 Daily State Brief explicitly reported incomplete verification of Stateboard, Activity Log, and Google Calendar. It listed no new assigned moves. Its completeness and stale-state rates cannot be compared as if both runs had equivalent input. The local result may be used as a frozen baseline for a future same-snapshot ChatGPT run.
