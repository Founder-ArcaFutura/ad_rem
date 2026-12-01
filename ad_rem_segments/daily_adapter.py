"""Stateboard adapter for generic segmented workflow primitives."""
from collections import Counter
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from ad_rem_daily import modules as daily
from ad_rem_workflows.builtins import register
from ad_rem_workflows.core import Manifest, Module, Port, ValidationError
from .runtime import bytes_json


def open_daily(context):
    path = getattr(context,"daily_db",None)
    if not path:
        raise ValidationError("No local Stateboard snapshot is configured")
    try:
        return sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)
    except sqlite3.Error as error:
        raise ValidationError("The Stateboard snapshot is unavailable") from error


def index(inputs, config, context):
    with closing(open_daily(context)) as db:
        row = db.execute("SELECT id,metadata FROM daily_snapshot ORDER BY rowid DESC LIMIT 1").fetchone()
        if not row:
            raise ValidationError("No Stateboard snapshot is available")
        dataset, metadata = row[0],json.loads(row[1])
        day = daily.date_only(config["as_of"])
        if config["as_of"] and day is None:
            raise ValidationError("Use YYYY-MM-DD for the briefing date")
        if day is None:
            day = datetime.now(ZoneInfo(metadata["timezone"])).date()
        start = day-timedelta(days=config["lookback_days"]-1)
        members, names, counts, dates = {}, {}, Counter(), []
        old_history = Counter()
        scanned = 0
        for tab,number,first,second,front in db.execute(
            """SELECT tab,row_number,json_extract(values_json,'$[0]'),json_extract(values_json,'$[1]'),
                      json_extract(values_json,'$[3]')
               FROM daily_row WHERE snapshot_id=? AND row_number>1 ORDER BY tab,row_number""",
            (dataset,),
        ):
            counts[tab] += 1
            scanned += 1
            # Full history is indexed by date and front. Older text stays in the source store.
            if tab == "Activity Log":
                activity = daily.date_only(first or "")
                if activity:
                    dates.append(activity.isoformat())
                if not activity or not start <= activity <= day:
                    old_history["outside_lookback" if activity else "unparsed_date"] += 1
                    continue
                name = second
            elif tab == "Daily Tasks":
                name = front
            elif tab == "Stateboard":
                name = first
            else:
                key = "strategy"
                members.setdefault(key,[]).append([tab,number])
                continue
            key = "front:" + daily.normalized(str(name or ""))
            names.setdefault(key,str(name or ""))
            members.setdefault(key,[]).append([tab,number])
    return {"catalogue":{"dataset":dataset,"members":members,
                         "parameters":{"as_of":day.isoformat(),"lookback_days":config["lookback_days"]},
                         "source":{"dataset":dataset,"metadata":metadata,"counts":dict(counts),
                                   "names":names,"index_rows":scanned,"index_queries":2,
                                   "latest_activity":max(dates,default=None),
                                   "pre_scope_history_omissions":dict(old_history),
                                   "as_of":day.isoformat(),"since":start.isoformat()}}}


def retrieve(inputs, config, context):
    item = inputs["item"]
    if len(item["refs"]) > item["max_records"]:
        raise ValidationError("A canonical member exceeds the configured record limit")
    groups = {}
    if not item["refs"]:
        raise ValidationError("This stage has no source members")
    # Parameterized, exact canonical row addresses. A page never scans the workbook.
    refs = list(dict.fromkeys(tuple(value) for value in item["refs"]))
    with closing(open_daily(context)) as db:
        metadata = db.execute("SELECT metadata FROM daily_snapshot WHERE id=?",(item["dataset"],)).fetchone()
        if not metadata:
            raise ValidationError("The pinned Stateboard snapshot is unavailable")
        metadata = json.loads(metadata[0])
        flat = [field for ref in refs for field in ref]
        count = 0
        positions = ",".join("(?,?)" for _ in refs)
        for tab,gid,number,values in db.execute(
            f"""WITH wanted(tab,row_number) AS (VALUES {positions})
                SELECT r.tab,r.gid,r.row_number,r.values_json FROM daily_row r JOIN wanted w
                ON r.tab=w.tab AND r.row_number=w.row_number WHERE r.snapshot_id=? ORDER BY r.tab,r.row_number""",
            (*flat,item["dataset"]),
        ):
            count += 1
            groups.setdefault(tab,[{"row":1,"values":[]}]).append({
                "row":number,"values":json.loads(values),
                "source_ref":f'{metadata["spreadsheet"]}#gid={gid}&range=A{number}'})
    if count != len(refs):
        raise ValidationError("One or more pinned source rows are missing")
    return {"snapshot":{"id":item["dataset"],"metadata":metadata,"groups":groups}}


def scoped_history(inputs, config, context):
    return daily.history(inputs,inputs["item"]["parameters"],context)


def resolve(inputs, config, context):
    item,current,tasks,history,strategy = (inputs[key] for key in ("item","current","tasks","history","strategy"))
    snapshot = inputs["snapshot"]
    evidence = {"moves":current["moves"],"tasks":tasks["items"],"history":history["events"],"strategy":strategy["rules"]}
    input_bytes = bytes_json(evidence)
    maximum = item["max_context_bytes"]
    if type(maximum) is not int or maximum < 1 or input_bytes > maximum:
        raise ValidationError("The page exceeds its context boundary; reduce page size or adjust the provider limit")
    processor = context.segments.processor
    review = processor.process(evidence) if processor else {
        "observations":[],"unresolved":[],"usage":{"invocations":0,"provider":"none",
                                                  "input_tokens":None,"output_tokens":None},
    }
    terminal_tasks = [raw["source_ref"] for raw in snapshot["groups"].get("Daily Tasks",[])[1:]
                      if daily.field(raw["values"],4).upper() in daily.TERMINAL]
    states = {daily.normalized(row["front"]):row["state"] for row in current["fronts"]}
    excluded_history = []
    for raw in snapshot["groups"].get("Activity Log",[])[1:]:
        state = states.get(daily.normalized(daily.field(raw["values"],1)))
        if state in daily.TERMINAL:
            excluded_history.append([raw["source_ref"],"terminal_front_without_verified_dependency"])
        elif not state or state == "UNRESOLVED":
            excluded_history.append([raw["source_ref"],"unresolved_front_identity_or_state"])
    return {"stage":{"key":item["key"],"domain":item["domain"],"members":item["members"],
                     "metrics":{"records_retrieved":sum(len(rows)-1 for rows in snapshot["groups"].values()),
                                "source_queries":2,"context_bytes":input_bytes,
                                "model_usage":review["usage"],"unresolved_questions":len(review["unresolved"])},
                     "data":{"current":current,"tasks":tasks,"history":history,"strategy":strategy,
                             "terminal_tasks":terminal_tasks,"history_omissions":excluded_history,"advisory":review}}}


def aggregate(inputs, config, context):
    packaged = inputs["stages"]
    source = packaged["source"]
    ready = [item["stage"] for item in packaged["items"] if item["status"] in {"complete","reused"}]
    conflicts = {}
    tables = {}
    presence = {}
    for stage in ready:
        for key in stage["members"]:
            presence.setdefault(key,set()).add(stage["domain"])
        for group,field in (("current","fronts"),("current","moves"),("tasks","items"),
                            ("history","events"),("strategy","rules")):
            target = tables.setdefault((group,field),{})
            for row in stage["data"][group][field]:
                ref = row["source_ref"]
                previous = target.get(ref)
                if previous is not None and previous != row:
                    conflicts[ref] = {"source_ref":ref,"reason":"Different stage results for the same canonical row"}
                target.setdefault(ref,row)
        for group in ("current","tasks"):
            for conflict in stage["data"][group]["conflicts"]:
                conflicts.setdefault(canonical_conflict(conflict),conflict)
    # A conflicting canonical record is held out until a reviewer resolves it.
    def merged(group, field):
        return [row for ref,row in tables.get((group,field),{}).items() if ref not in conflicts]
    fronts = merged("current","fronts")
    moves, tasks = merged("current","moves"), merged("tasks","items")
    unique_terminal = set().union(*(set(stage["data"]["terminal_tasks"]) for stage in ready))
    history_omitted = Counter(source["pre_scope_history_omissions"])
    excluded = {tuple(entry) for stage in ready for entry in stage["data"]["history_omissions"]}
    history_omitted.update(reason for _,reason in excluded)
    history_rows = sorted(merged("history","events"),key=lambda row:row["date"],reverse=True)
    synthetic = {"id":source["dataset"],"metadata":source["metadata"],
                 "groups":{tab:[None]*(count+1) for tab,count in source["counts"].items()}}
    final = daily.summarize({
        "snapshot":synthetic,
        "current":{"fronts":fronts,"moves":moves,"conflicts":list(conflicts.values())},
        "tasks":{"items":tasks,"terminal_omitted":len(unique_terminal),"conflicts":[]},
        "history":{"as_of":source["as_of"],"since":source["since"],"latest_activity_date":source["latest_activity"],
                   "omitted":dict(history_omitted),"events":history_rows},
        "strategy":{"rules":merged("strategy","rules")},
    },config,context)["brief"]

    links = []
    name_index = {daily.normalized(name):key for key,name in source["names"].items() if len(name) >= 8}
    for row in moves:
        origin = "front:"+daily.normalized(row["front"])
        target = name_index.get(daily.normalized(row.get("waiting_on","")))
        if target and target != origin and presence.get(origin) and presence.get(target) and (
            presence[origin].isdisjoint(presence[target])
        ):
            links.append({"from":row["front"],"to":source["names"][target],"status":"explicit name match",
                          "source_ref":row["source_ref"]})
    for item in packaged["dependencies"]:
        origin, target = item["from"],item["to"]
        links.append({**item,"from_domains":sorted(presence.get(origin,())),
                      "to_domains":sorted(presence.get(target,())),
                      "status":"declared" if origin in presence and target in presence
                               else "unresolved member or stage"})
    final["segmented"] = {"plan_id":packaged["plan_id"],"complete":packaged["complete"] and not conflicts,
                          "omitted_members":packaged["omitted_members"],"unmatched_members":packaged["unmatched_members"],
                          "cross_domain_dependencies":links,
                          "stages":[{key:item[key] for key in ("key","status","attempt")} for item in packaged["items"]],
                          "unresolved_questions":sum(stage["metrics"]["unresolved_questions"] for stage in ready)}
    if not final["segmented"]["complete"]:
        final["verification"] = "partial_segmented_snapshot"
    synthesis = {
        "as_of":final["as_of"],"verification":final["verification"],"snapshot_id":final["snapshot_id"],
        "coverage":final["coverage"]["front_states"],"open_commitments":[
            {"task_id":item["task_id"],"task":item["task"],"owner":item["owner"],"status":item["status"],
             "source_ref":item["source_ref"]} for item in final["outstanding_commitments"]],
        "recent_activity":final["recent_activity"],"upcoming":final["upcoming"],
        "cross_domain_dependencies":links,"conflicts":final["conflicts"],
        "omitted_members":packaged["omitted_members"],"source_dependencies":final["source_dependencies"],
        "unresolved_questions":final["segmented"]["unresolved_questions"],
    }
    return {"brief":final,"synthesis":synthesis}


def canonical_conflict(conflict):
    refs = conflict.get("source_refs") or (conflict.get("source_ref",""),)
    return (conflict["reason"],*refs)


def install(registry):
    registry.register_type("SegmentSynthesis",lambda value: isinstance(value,dict) and "snapshot_id" in value,
                           {"type":"object","required":["snapshot_id"]})
    snap = {"snapshot":Port("StateboardSnapshot")}
    item = {"item":Port("SegmentItem")}
    current = {"current":Port("StateboardProjection")}
    tasks = {"tasks":Port("StateboardCommitments")}
    history = {"history":Port("StateboardHistory")}
    strategy = {"strategy":Port("StateboardConstraints")}
    stage = {"stage":Port("SegmentResult")}
    def add(id,label,icon,func,inputs,outputs,config=None):
        register(registry,id,label,icon,func,inputs=inputs,outputs=outputs,config=config,
                 permissions=("daily.read",),intended_use=label,
                 guarantees="Carries canonical row references across domain stages.",
                 limitations="The pinned snapshot supplies this source.")
    add("daily.segment_index","Index Stateboard domains","sources",index,{},{"catalogue":Port("SegmentCatalogue")},
        {"as_of":{"type":"string","default":""},"lookback_days":{"type":"integer","default":3,"minimum":1}})
    add("daily.segment_read","Read canonical source page","inbox",retrieve,item,snap)
    add("daily.segment_history","Read historical changes for this page","search",scoped_history,{**item,**snap,**current},history)
    add("daily.segment_resolve","Resolve this domain page","tag",resolve,
        {**item,**snap,**current,**tasks,**history,**strategy},stage)
    add("daily.segment_merge","Synthesize resolved domains","packet",aggregate,{"stages":Port("SegmentResults")},
        {"brief":Port("DailyStateBrief"),"synthesis":Port("SegmentSynthesis")},{"upcoming_days":{"type":"integer","default":7,"minimum":1}})
    def node(module, **inputs):
        return {"module":[module,1],"inputs":inputs}
    nested = {"schema_version":1,"nodes":{
        "acquire":node("daily.segment_read",item=["$input","item"]),
        "state":node("daily.project",snapshot=["acquire","snapshot"]),
        "tasks":node("daily.commitments",snapshot=["acquire","snapshot"],current=["state","current"]),
        "recent":node("daily.segment_history",item=["$input","item"],snapshot=["acquire","snapshot"],current=["state","current"]),
        "rules":node("daily.constraints",snapshot=["acquire","snapshot"]),
        "resolve":node("daily.segment_resolve",item=["$input","item"],snapshot=["acquire","snapshot"],
                       current=["state","current"],tasks=["tasks","tasks"],history=["recent","history"],strategy=["rules","strategy"]),
    },"outputs":{"stage":["resolve","stage"]}}
    registry.register(Module(Manifest(
        id="daily.segment_worker",version=1,label="Daily domain worker",icon="layers",
        description="Acquire, interpret and resolve one scoped Stateboard page.",
        intended_use="Invoke for a single page of a configured domain.",
        preconditions=("Pinned snapshot and member addresses.",),guarantees=("Provenance and scoped results.",),
        limitations=("Model annotations are advisory.",),examples=({},),
        inputs=item,outputs=stage,permissions=("daily.read",),
    ),graph=nested))
