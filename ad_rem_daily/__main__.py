"""Import and run a private Stateboard pilot."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from ad_rem_intelligence.runtime import bind_workspace
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.service import WorkflowService, canonical
from .modules import install
from .snapshot import import_snapshot


WORKFLOW = "daily_state_brief"
WORKSPACE = "daily-pilot"


def verify(snapshot, brief):
    """Score the packet against sheet status and task IDs, independently of graph nodes."""
    tabs = snapshot["sheets"]
    statuses = {row["values"][0]: row["values"][1] for row in tabs["Stateboard"]["rows"][1:]}
    expected = {row["values"][1] for row in tabs["Daily Tasks"]["rows"][1:]
                if row["values"][4] in {"ACTIVE","WAITING","DELEGATED","BLOCKED","SCHEDULED","CARRIED FORWARD"}}
    seen = {item["task_id"] for item in brief["outstanding_commitments"]}
    stale = [row["front"] for row in brief["fronts"]
             if row["source_state"] != statuses.get(row["front"])]
    irrelevant = [event["source_ref"] for event in brief["recent_activity"] if
                  statuses.get(event["front"]) in {"DONE","CLOSED"} or
                  not brief["coverage"]["activity_window_start"] <= event["date"] <= brief["as_of"]]
    return {
        "required_tasks":len(expected),"recalled_tasks":len(expected & seen),
        "missing_task_ids":sorted(expected - seen),"extra_task_ids":sorted(seen - expected),
        "front_state_comparison_count":len(statuses),"snapshot_state_mismatches":stale,
        "history_outside_policy":irrelevant,"snapshot_bytes":len(canonical(snapshot).encode()),
        "brief_bytes":len(canonical(brief).encode()),
        "semantic_relevance":"not human-adjudicated",
        "legacy_parity":"not scoreable unless the existing briefing used the identical snapshot",
    }


def markdown(brief):
    fresh = brief["freshness"]
    lines = [
        f"# Daily State Brief · {brief['as_of']}","",
        "**Verification · workbook snapshot.** Gmail, GitHub and Calendar are pending.",
        f"Workbook updated {fresh['workbook_modified_at']}. Snapshot captured {fresh['snapshot_captured_at']}. "
        f"Latest Activity Log row date {fresh['latest_activity_date']}.","",
        "## Campaign state","",
        " · ".join(f"{key} {value}" for key,value in sorted(brief["coverage"]["front_states"].items())),"",
        "## Moves and dependencies","",
    ]
    for item in brief["outstanding_commitments"]:
        date_condition = item["not_before_or_due"]
        lines.append(
            f"- **{item['front']}** · {item['task']} ({item['status']}, owner {item['owner'] or 'unrecorded'}). "
            f"{item['next_action']}"+(f" Timing or condition · {date_condition}." if date_condition else "")
            +f" [Task {item['task_id']}]({item['source_ref']})"
        )
    lines.extend(["","## Front action register",""])
    for item in brief["front_next_moves"]:
        next_move = item.get("next_move") or "No next move recorded."
        dependency = item.get("waiting_on")
        condition = item.get("not_before")
        lines.append(f"- **{item['front']}** · {item['state']}. {next_move}"
                     +(f" Waiting on {dependency}." if dependency else "")
                     +(f" Timing or condition · {condition}." if condition else "")
                     +f" [Current row]({item['source_ref']})")
    lines.extend(["","## Recent movement",""])
    for item in brief["recent_activity"]:
        lines.append(f"- {item['date']} · **{item['front']}** · {item['event']} [Activity row]({item['source_ref']})")
    if not brief["recent_activity"]:
        lines.append("No eligible Activity Log events in the configured window.")
    lines.extend(["","## Upcoming obligations and eligibility dates",""])
    for item in brief["upcoming"]:
        lines.append(f"- {item['date']} · {item['title']} "
                     f"({item['kind']}) [Source]({item['source_ref']})")
    for item in brief["unverified_timing"]:
        lines.append(f"- {item['date']} · {item['title']} · Unverified timing. "
                     f"{item['condition']} [Source]({item['source_ref']})")
    if any(item["year_inferred"] for item in brief["upcoming"] + brief["unverified_timing"]):
        lines.append("Dates without an explicit year use the briefing year. Verify against the source.")
    if not brief["upcoming"]:
        lines.append("No explicit dates in the configured window. Calendar timing remains unverified.")
    lines.extend(["","## Strategic constraints",""])
    for item in brief["strategic_constraints"]:
        text = item.get("rule") or " · ".join(filter(None,(item.get("gate"),item.get("allocation"))))
        lines.append(f"- **{item['name']}** · {text} [Strategy row]({item['source_ref']})")
    lines.extend(["","## Coverage and reconciliation flags",""])
    for item in brief["conflicts"]:
        refs = item.get("source_refs") or [item["source_ref"]]
        lines.append(f"- {item['reason']} · {item.get('front') or item.get('task_id') or 'worksheet row'}. "
                     +" ".join(f"[Source]({ref})" for ref in refs))
    lines.append(f"- {brief['coverage']['task_front_unmatched']} outstanding task rows have no exact front match.")
    lines.append(f"- {brief['omissions']['terminal_task_rows']} terminal task rows omitted.")
    lines.append(f"- {brief['omissions']['timing_conditions_without_parseable_dates']} task timing conditions "
                 "need interpretation. They remain attached to their tasks.")
    if brief["coverage"]["missing_worksheets"]:
        lines.append("- Missing worksheet coverage · " + ", ".join(brief["coverage"]["missing_worksheets"]))
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot",type=Path)
    parser.add_argument("--pilot-db",type=Path,required=True)
    parser.add_argument("--workflow-db",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--as-of")
    args=parser.parse_args()
    snapshot=json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
    snapshot_id=import_snapshot(args.pilot_db,snapshot)
    registry=make_registry()
    install(registry)
    graph=json.loads((Path(__file__).resolve().parent.parent/"templates/daily_state_brief.json").read_text(encoding="utf-8"))
    if args.as_of:
        graph["nodes"]["recent"].setdefault("config",{})["as_of"]=args.as_of
    with closing(sqlite3.connect(args.workflow_db)) as db:
        bind_workspace(db,WORKSPACE)
        service=WorkflowService(db,registry)
        version=service.latest_version(WORKFLOW)
        if version==0 or service.graph(WORKFLOW,version)!=graph:
            plan=service.propose(WORKFLOW,graph,base_version=version)
            version=service.approve(WORKFLOW,graph,base_version=version,digest=plan["digest"],
                                    operator="local-daily-pilot",grants=("daily.read",))
        result=[]
        run_id=service.execute(WORKFLOW,version,grants=("daily.read",),
                               context=SimpleNamespace(daily_db=args.pilot_db),on_result=result.append)
    if result[0]["status"]!="completed":
        parser.exit(1,"Daily workflow failed. Inspect the run trace.\n")
    brief=result[0]["outputs"]["brief"]
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/"daily-state-brief.json").write_text(json.dumps(brief,indent=2,ensure_ascii=False),encoding="utf-8")
    (args.output/"daily-state-brief.md").write_text(markdown(brief),encoding="utf-8")
    audit=verify(snapshot,brief)
    audit.update(snapshot_id=snapshot_id,run_id=run_id,workflow_version=version,
                 packet_sha256=sha256(canonical(brief).encode()).hexdigest())
    (args.output/"acceptance.json").write_text(json.dumps(audit,indent=2),encoding="utf-8")
    print(json.dumps(audit))


if __name__=="__main__":
    main()
