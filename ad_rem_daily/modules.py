"""Reusable Daily State Brief modules registered with the existing runtime."""
import calendar
from collections import Counter
from datetime import date, datetime, timedelta
import re
from zoneinfo import ZoneInfo

from ad_rem_workflows.builtins import register
from ad_rem_workflows.core import Port, ValidationError
from .snapshot import REQUIRED, load_snapshot


TERMINAL = {"DONE","CLOSED"}
STATES = {"ACTIVE","WAITING","DELEGATED","BLOCKED","SCHEDULED","DONE","CLOSED"}
TASK_OPEN = (STATES - TERMINAL) | {"CARRIED FORWARD"}


def field(values, index):
    return values[index].strip() if index < len(values) and isinstance(values[index],str) else ""


def normalized(value):
    return " ".join(value.casefold().split())


def date_only(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def explicit_date(value):
    match = re.search(r"\b\d{4}-\d\d-\d\d\b",value)
    return date_only(match[0]) if match else None


MONTHS = {value.casefold(): index for index in range(1,13)
          for value in (calendar.month_name[index],calendar.month_abbr[index])}
MONTH_DAY = re.compile(r"\b(" + "|".join(sorted(MONTHS,key=len,reverse=True))
                       + r")\.?\s+(\d{1,2})(?:,?\s+(20\d{2}))?\b",re.I)


def date_candidates(value, year):
    for segment in re.split(r"[;\n]", value):
        found = []
        for iso in re.findall(r"\b\d{4}-\d\d-\d\d\b",segment):
            parsed = date_only(iso)
            if parsed:
                found.append((parsed, False))
        for match in MONTH_DAY.finditer(segment):
            month, day, supplied = match.groups()
            try:
                found.append((date(int(supplied) if supplied else year, MONTHS[month.casefold()], int(day)),
                              supplied is None))
            except ValueError:
                continue
        for parsed, assumed in dict.fromkeys(found):
            yield parsed, assumed, segment.strip()


def compact(value, size=320):
    return value if len(value) <= size else value[:size].rsplit(" ",1)[0]+"…"


def read(inputs, config, context):
    return {"snapshot":load_snapshot(getattr(context,"daily_db",None))}


def projection(group):
    fronts, seen, conflicts = [], {}, []
    for raw in group[1:]:
        values = raw["values"]
        name, source_state = field(values,0),field(values,1).upper()
        state = "BLOCKED" if source_state == "BLOCKED EXTERNAL" else source_state
        if not name:
            conflicts.append({"reason":"Missing front identity","source_ref":raw["source_ref"]})
            continue
        if state not in STATES:
            conflicts.append({"front":name,"reason":"Unrecognized Stateboard status","source_ref":raw["source_ref"]})
        key = normalized(name)
        if key in seen:
            conflicts.append({"front":name,"reason":"Multiple current Stateboard rows for this front",
                              "source_refs":[seen[key]["source_ref"],raw["source_ref"]]})
        item = {"front":name,"state":state if state in STATES else "UNRESOLVED",
                "source_state":source_state,"source_ref":raw["source_ref"],
                "last_movement":field(values,2),"waiting_on":field(values,3),
                "next_move":field(values,4),"not_before":field(values,5),"notes":field(values,6)}
        fronts.append(item)
        seen[key] = item
    duplicate_names = {item["front"] for item in conflicts if "source_refs" in item}
    keys = {normalized(name) for name in duplicate_names}
    for item in fronts:
        if normalized(item["front"]) in keys:
            item["state"] = "UNRESOLVED"
    return fronts, conflicts


def current(inputs, config, context):
    groups = inputs["snapshot"]["groups"]
    fronts, conflicts = projection(groups.get("Stateboard",[]))
    thin, moves = [], []
    for row in fronts:
        details = {"front":row["front"],"state":row["state"],"source_state":row["source_state"],
                   "source_ref":row["source_ref"]}
        thin.append(details)
        if row["state"] in TERMINAL or row["state"] == "UNRESOLVED":
            continue
        fields = {key:compact(row[key]) for key in ("next_move","waiting_on","not_before") if row[key]}
        moves.append({**details,**fields,"owner":None,"owner_note":"Front has no dedicated owner field.",
                      "truncated_fields":[key for key in fields if fields[key]!=row[key]]})
    return {"current":{"fronts":thin,"moves":moves,"conflicts":conflicts}}


def obligations(inputs, config, context):
    groups = inputs["snapshot"]["groups"]
    state_by_front = {normalized(row["front"]):row["state"] for row in inputs["current"]["fronts"]}
    items, terminal, conflicts, task_ids = [], 0, [], set()
    for raw in groups.get("Daily Tasks",[])[1:]:
        values = raw["values"]
        state, name = field(values,4).upper(),field(values,3)
        task_id = field(values,1)
        if task_id in task_ids or not task_id:
            conflicts.append({"task_id":task_id,"reason":"Duplicate or missing task ID","source_ref":raw["source_ref"]})
        task_ids.add(task_id)
        if state in TERMINAL:
            terminal += 1
            continue
        if state not in TASK_OPEN:
            conflicts.append({"task_id":task_id,"reason":"Unrecognized task status","source_ref":raw["source_ref"]})
            continue
        matched = state_by_front.get(normalized(name))
        if matched in TERMINAL or matched == "UNRESOLVED":
            conflicts.append({"task_id":task_id,"front":name,"reason":"Open task conflicts with front state",
                              "source_ref":raw["source_ref"]})
        due = field(values,9)
        items.append({"task_id":task_id,"task":compact(field(values,2),240),
                      "front":name,"status":state,"owner":field(values,5) or None,
                      "next_action":compact(field(values,8)),"not_before_or_due":due,
                      "explicit_date":explicit_date(due).isoformat() if explicit_date(due) else None,
                      "front_state":matched,"source_ref":raw["source_ref"]})
    return {"tasks":{"items":items,"terminal_omitted":terminal,"conflicts":conflicts}}


def history(inputs, config, context):
    snapshot = inputs["snapshot"]
    as_of = date_only(config["as_of"])
    if config["as_of"] and not as_of:
        raise ValidationError("Use YYYY-MM-DD for the briefing date")
    if not as_of:
        as_of = datetime.now(ZoneInfo(snapshot["metadata"]["timezone"])).date()
    since = as_of - timedelta(days=config["lookback_days"]-1)
    fronts = {normalized(row["front"]):row["state"] for row in inputs["current"]["fronts"]}
    events, omitted, date_seen = [], Counter(), []
    for raw in snapshot["groups"].get("Activity Log",[])[1:]:
        values = raw["values"]
        day, name = date_only(field(values,0)),field(values,1)
        state = fronts.get(normalized(name))
        if day:
            date_seen.append(day.isoformat())
        if not day:
            omitted["unparsed_date"] += 1
        elif not since <= day <= as_of:
            omitted["outside_lookback"] += 1
        elif state in TERMINAL:
            omitted["terminal_front_without_verified_dependency"] += 1
        elif not state or state == "UNRESOLVED":
            omitted["unresolved_front_identity_or_state"] += 1
        else:
            detail = field(values,3)
            events.append({"front":name,"date":day.isoformat(),"event":compact(detail,390),
                           "truncated":len(detail)>390,"original_reference":field(values,2),
                           "source_ref":raw["source_ref"],"role":"historical evidence"})
    return {"history":{"as_of":as_of.isoformat(),"since":since.isoformat(),
                       "latest_activity_date":max(date_seen,default=None),"omitted":dict(omitted),
                       "events":sorted(events,key=lambda item:item["date"],reverse=True)}}


def constraints(inputs, config, context):
    rows = inputs["snapshot"]["groups"].get("Portfolio Strategy",[])
    rules = []
    for raw in rows:
        values = raw["values"]
        if raw["row"] in range(2,9):
            text = field(values,1)
            rules.append({"name":field(values,0),"rule":compact(text,550),"truncated":len(text)>550,
                          "source_ref":raw["source_ref"]})
        elif raw["row"] >= 10:
            gate, allocation = field(values,5),field(values,6)
            rules.append({"name":field(values,0),"gate":compact(gate),"allocation":compact(allocation),
                          "truncated":any(len(value)>320 for value in (gate,allocation)),
                          "source_ref":raw["source_ref"]})
    return {"strategy":{"rules":rules}}


def summarize(inputs, config, context):
    snapshot, current_data = inputs["snapshot"],inputs["current"]
    tasks, hist, strategy = inputs["tasks"],inputs["history"],inputs["strategy"]
    metadata = snapshot["metadata"]
    as_of = date.fromisoformat(hist["as_of"])
    through = as_of + timedelta(days=config["upcoming_days"])
    upcoming, timing_watch, unresolved_timing = [], [], 0
    for item, title, condition, status in (
        *((item,item["task_id"],item["not_before_or_due"],item["status"]) for item in tasks["items"]),
        *((item,item["front"],item.get("not_before",""),item["state"]) for item in current_data["moves"]),
    ):
        if not condition or item.get("front_state") in TERMINAL | {"UNRESOLVED"}:
            continue
        parsed = list(date_candidates(condition,as_of.year))
        if not parsed:
            unresolved_timing += 1
        for due, assumed, segment in parsed:
            if not as_of <= due <= through:
                continue
            lower = segment.casefold()
            if re.search(r"\b(satisfied|completed|already sent|now past)\b", lower):
                continue
            tentative = bool(re.search(r"\b(proposed|tentative|suggested|expected|unconfirmed|approximately|await)\b",lower))
            deadline = bool(re.search(r"\b(deadline|due|submit by|cutoff)\b",lower))
            kind = ("deadline" if deadline else "scheduled (Stateboard only)" if status == "SCHEDULED"
                    else "unverified timing condition")
            entry = {"title":title,"date":due.isoformat(),"year_inferred":assumed,"kind":kind,
                     "condition":compact(segment,240),"owner":item.get("owner"),"source_ref":item["source_ref"]}
            if (deadline or status == "SCHEDULED") and not tentative:
                upcoming.append(entry)
            else:
                timing_watch.append(entry)
    missing = [tab for tab in (*REQUIRED,"Portfolio Strategy") if not snapshot["groups"].get(tab)]
    grouped = Counter(row["state"] for row in current_data["fronts"])
    packet = {
        "snapshot_id":snapshot["id"],"snapshot":metadata,"as_of":as_of.isoformat(),
        "verification":"snapshot_only",
        "freshness":{"workbook_modified_at":metadata["modified_at"],"snapshot_captured_at":metadata["created_at"],
                     "latest_activity_date":hist["latest_activity_date"]},
        "source_dependencies":[{"source":source,"status":"not_ingested"}
                               for source in ("Gmail","GitHub","Google Calendar")],
        "coverage":{"front_states":dict(grouped),"worksheet_data_rows":{
            tab:max(0,len(rows)-1) for tab,rows in snapshot["groups"].items()
        },"missing_worksheets":missing,"task_front_unmatched":sum(item["front_state"] is None for item in tasks["items"]),
        "front_owner_field":"unavailable","activity_window_start":hist["since"]},
        "fronts":current_data["fronts"],"front_next_moves":current_data["moves"],
        "outstanding_commitments":tasks["items"],"recent_activity":hist["events"],"strategic_constraints":strategy["rules"],
        "upcoming":sorted(upcoming,key=lambda item:item["date"]),
        "unverified_timing":sorted(timing_watch,key=lambda item:item["date"]),
        "omissions":{"terminal_task_rows":tasks["terminal_omitted"],"history":hist["omitted"],
                     "timing_conditions_without_parseable_dates":unresolved_timing,
                     "text_shortened":"Selection retains original source links. Ellipses indicate shortening."},
        "conflicts":current_data["conflicts"]+tasks["conflicts"],
    }
    return {"brief":packet}


def install(registry):
    schema = {
        "StateboardSnapshot": ("id","metadata","groups"),
        "StateboardProjection": ("fronts","moves","conflicts"),
        "StateboardCommitments": ("items","conflicts"),
        "StateboardHistory": ("events","omitted","as_of"),
        "StateboardConstraints": ("rules",),
        "DailyStateBrief": ("snapshot_id","coverage","source_dependencies","fronts"),
    }
    for name, fields in schema.items():
        registry.register_type(name,lambda result,fields=fields:isinstance(result,dict) and
                               all(key in result for key in fields),{"type":"object","required":list(fields)})
    snap = {"snapshot":Port("StateboardSnapshot")}
    now = {"current":Port("StateboardProjection")}
    todo = {"tasks":Port("StateboardCommitments")}
    recent = {"history":Port("StateboardHistory")}
    strategy = {"strategy":Port("StateboardConstraints")}
    def add(id,label,icon,execute,inputs,outputs,intent,promise,limit,config=None):
        register(registry,id,label,icon,execute,inputs=inputs,outputs=outputs,
                 permissions=("daily.read",),config=config,intended_use=intent,guarantees=promise,limitations=limit)
    add("daily.snapshot","Read Stateboard snapshot","inbox",read,{},snap,
        "Load an authorized pilot snapshot.","Uses one pinned snapshot per run.","The snapshot has no live connector access.")
    add("daily.project","Project current fronts","layers",current,snap,now,
        "Read authoritative front statuses and dependencies.","Keeps original and normalized status.",
        "Owner is only available via explicit task data.")
    add("daily.commitments","Collect commitments","list",obligations,{**snap,**now},todo,
        "Collect outstanding tasks.","Preserves task owner and source row.","Unmatched task fronts are flagged.")
    add("daily.history","Select recent activity","search",history,{**snap,**now},recent,
        "Recall relevant recent Activity Log rows.","Activity entries cannot update current status.",
        "Evidence with unresolved or terminal fronts is omitted.",{
            "as_of":{"type":"string","default":""},"lookback_days":{"type":"integer","minimum":1,"default":3}})
    add("daily.constraints","Read strategic constraints","filter",constraints,snap,strategy,
        "Retrieve standing portfolio rules and pathway gates.","Includes row references.","Uses the snapshot's strategy tab.")
    add("daily.assemble","Assemble Daily State Brief","packet",summarize,{**snap,**now,**todo,**recent,**strategy},
        {"brief":Port("DailyStateBrief")},"Provide briefing context with freshness and provenance.",
        "Makes verification gaps and conflicts explicit.","Has snapshot coverage only.",
        {"upcoming_days":{"type":"integer","minimum":1,"default":7}})
