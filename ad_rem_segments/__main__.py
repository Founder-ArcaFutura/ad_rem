"""Compare segmented Daily State Brief execution against a frozen single packet."""
import argparse
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from ad_rem_daily.__main__ import WORKSPACE, markdown, verify
from ad_rem_daily.modules import install as daily
from ad_rem_intelligence.providers import Ollama
from ad_rem_intelligence.runtime import bind_workspace
from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.service import WorkflowService, canonical
from . import daily_adapter, runtime
from .processors import LocalAnalysis, OllamaAnalysis
from .storage import SegmentStore


WORKFLOW = "segmented_daily_state_brief"


def registry():
    modules = make_registry()
    daily(modules)
    runtime.install(modules)
    daily_adapter.install(modules)
    return modules


def starter_domains(catalogue, size):
    """Generate neutral draft groups. The operator may replace these memberships."""
    names = sorted(member for member in catalogue["members"] if member != "strategy")
    groups = [{"id":f"fronts-{index // size + 1:02d}","members":names[index:index+size]}
              for index in range(0,len(names),size)]
    if "strategy" in catalogue["members"]:
        groups.append({"id":"shared-strategy","members":["strategy"]})
    # Demonstrate overlap against the same canonical IDs.
    if groups and names:
        groups.append({"id":"overlap-review","members":names[:1]})
    return groups


def measurements(snapshot, baseline, brief, stages, attempts):
    completed = [item["stage"]["metrics"] for item in stages["items"] if item["status"] in ("complete","reused")]
    executed = [item["stage"]["metrics"] for item in stages["items"] if item["status"] == "complete"]
    def signature(rows, fields):
        return sorted(tuple(str(row.get(key)) for key in fields) for row in rows)
    collected = verify(snapshot,brief)
    return {
        "baseline":{
            "context_bytes_if_sent_once":runtime.bytes_json(baseline),
            "rows_loaded":sum(max(0,len(tab["rows"])-1) for tab in snapshot["sheets"].values()),
            "snapshot_queries":2,
        },
        "segmented":{
            "peak_invocation_bytes":max((row["context_bytes"] for row in completed),default=0),
            "total_invocation_bytes":sum(row["context_bytes"] for row in completed),
            "new_invocation_bytes_this_run":sum(row["context_bytes"] for row in executed),
            "invocations":sum(row["model_usage"]["invocations"] for row in completed),
            "source_rows_retrieved":sum(row["records_retrieved"] for row in completed),
            "new_source_rows_this_run":sum(row["records_retrieved"] for row in executed),
            "page_queries":sum(row["source_queries"] for row in completed),
            "planning_rows_scanned":stages["source"]["index_rows"],
            "planning_queries":stages["source"]["index_queries"],
            "stages_reused":sum(item["status"]=="reused" for item in stages["items"]),
            "attempts":dict(Counter(item["status"] for item in attempts)),
            "full_final_brief_bytes":runtime.bytes_json(brief),
            "live_connector_calls":0,
        },
        "accuracy":{
            "same_front_state":signature(brief["fronts"],("source_ref","state"))==
                               signature(baseline["fronts"],("source_ref","state")),
            "same_commitments_and_owners":signature(brief["outstanding_commitments"],
                ("task_id","status","owner","next_action","front_state","source_ref"))==signature(
                    baseline["outstanding_commitments"],("task_id","status","owner","next_action","front_state","source_ref")),
            "same_front_actions":signature(brief["front_next_moves"],("source_ref","next_move","waiting_on","not_before"))==
                                 signature(baseline["front_next_moves"],("source_ref","next_move","waiting_on","not_before")),
            "same_upcoming_refs":signature(brief["upcoming"],("source_ref","date","kind"))==
                                 signature(baseline["upcoming"],("source_ref","date","kind")),
            "same_history_refs":signature(brief["recent_activity"],("source_ref",))==
                                signature(baseline["recent_activity"],("source_ref",)),
            "same_strategy_refs":signature(brief["strategic_constraints"],("source_ref",))==
                                 signature(baseline["strategic_constraints"],("source_ref",)),
            "required_tasks":collected["required_tasks"],"recalled_tasks":collected["recalled_tasks"],
        },
        "plan_id":stages["plan_id"],"complete":brief["segmented"]["complete"],
        "measurement_notes":"UTF-8 bytes of canonical JSON, not token estimates. Baseline was not submitted to a model.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot-dir",type=Path,default=Path(".adrem-pilot"))
    parser.add_argument("--domains",type=Path,help="Replace workspace domain definitions from JSON")
    parser.add_argument("--generate-domains",type=int,metavar="FRONTS")
    parser.add_argument("--scope",default="daily-acceptance")
    parser.add_argument("--as-of",default="2026-12-01")
    parser.add_argument("--concurrency",type=int,default=1)
    parser.add_argument("--lease-seconds",type=int,default=300)
    parser.add_argument("--interrupt-item",help="Test only. Leave the named claimed stage unfinished")
    parser.add_argument("--ollama-endpoint")
    parser.add_argument("--model")
    args=parser.parse_args()
    root=args.pilot_dir
    store=SegmentStore(root/"segments.sqlite",WORKSPACE)
    modules=registry()
    processor=LocalAnalysis()
    if args.ollama_endpoint:
        if not args.model:
            parser.error("--model is required with --ollama-endpoint")
        processor=OllamaAnalysis(Ollama(args.ollama_endpoint,args.model,os.environ.get("AD_REM_OLLAMA_TOKEN","")),
                                 f"ollama/{args.ollama_endpoint}/{args.model}")
    session=runtime.SegmentRuntime(store,modules,frozenset({"daily.read","segments.run"}),processor,args.interrupt_item)
    context=SimpleNamespace(daily_db=root/"pilot.sqlite",segments=session)
    graph=json.loads((Path(__file__).resolve().parent.parent/"templates/daily_state_brief_segmented.json").read_text())
    graph["nodes"]["catalogue"]["config"]["as_of"]=args.as_of
    graph["nodes"]["stages"]["config"].update(concurrency=args.concurrency,run_scope=args.scope,
                                             lease_seconds=args.lease_seconds)
    if args.generate_domains is not None:
        if args.generate_domains<1:
            parser.error("Domain size must be positive")
        catalogue=daily_adapter.index({},graph["nodes"]["catalogue"]["config"],context)["catalogue"]
        domains=starter_domains(catalogue,args.generate_domains)
        store.configure(domains)
        (root/"segment-domains.json").write_text(json.dumps(domains,indent=2,ensure_ascii=False),encoding="utf-8")
    if args.domains:
        store.configure(json.loads(args.domains.read_text(encoding="utf-8-sig")))
    with closing(sqlite3.connect(root/"segmented-workflows.sqlite")) as db:
        bind_workspace(db,WORKSPACE)
        service=WorkflowService(db,modules)
        version=service.latest_version(WORKFLOW)
        if not version or service.graph(WORKFLOW,version)!=graph:
            proposed=service.propose(WORKFLOW,graph,base_version=version)
            version=service.approve(WORKFLOW,graph,base_version=version,digest=proposed["digest"],
                                    operator="local-segment-pilot",grants=session.grants)
        outcome=[]
        run_id=service.execute(WORKFLOW,version,grants=session.grants,context=context,on_result=outcome.append)
    result=outcome[0]
    if result["status"]!="completed":
        print(json.dumps({"error":"Segmented workflow did not complete", "trace":[
            {k:step[k] for k in ("node","status","error") if k in step} for step in result["trace"]]}))
        raise SystemExit(1)
    brief=result["outputs"]["brief"]
    stages=next(entry["result"]["stages"] for entry in result["trace"] if entry["node"]=="stages")
    baseline=json.loads((root/"daily-state-brief.json").read_text(encoding="utf-8"))
    snapshot=json.loads((root/"stateboard-snapshot.json").read_text(encoding="utf-8"))
    if baseline["snapshot_id"] != brief["snapshot_id"] or baseline["as_of"] != brief["as_of"]:
        parser.error("Compare briefs from the same frozen snapshot and briefing date")
    report=measurements(snapshot,baseline,brief,stages,store.attempts(stages["plan_id"]))
    report.update(run_id=run_id,workflow_version=version)
    synthesis = result["outputs"]["synthesis"]
    report["segmented"]["synthesis_bytes"] = runtime.bytes_json(synthesis)
    (root/"segmented-synthesis.json").write_text(json.dumps(synthesis,indent=2,ensure_ascii=False),encoding="utf-8")
    (root/"segmented-acceptance.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    (root/"segmented-daily-state-brief.json").write_text(json.dumps(brief,indent=2,ensure_ascii=False),encoding="utf-8")
    (root/"segmented-daily-state-brief.md").write_text(markdown(brief),encoding="utf-8")
    print(json.dumps(report))


if __name__=="__main__":
    main()
