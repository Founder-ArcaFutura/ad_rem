"""Generic domain iteration and registered-composite invocation modules."""
from concurrent.futures import ThreadPoolExecutor
import json
from time import perf_counter
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Protocol

from ad_rem_workflows.builtins import register
from ad_rem_workflows.core import Port, ValidationError, run
from ad_rem_workflows.service import canonical
from .storage import digest, validate_domains


class StageProcessor(Protocol):
    identity: str

    def process(self, payload: dict) -> dict:
        """Return advisory observations and provider-reported usage."""
        ...


@dataclass
class SegmentRuntime:
    store: object
    registry: object
    grants: frozenset[str]
    processor: StageProcessor | None = None
    interrupt_item: str | None = None
    allowed_child_effects: tuple[str, ...] = ()

    def composite(self, reference):
        module = self.registry.get(reference)
        manifest = module.manifest
        if module.graph is None or manifest.inputs != {"item":Port("SegmentItem")} or (
            manifest.outputs != {"stage":Port("SegmentResult")}
        ):
            raise ValidationError("The subworkflow must implement the segment item/result contract")
        if set(manifest.permissions) - self.grants:
            raise ValidationError("Subworkflow permissions exceed the host grants")
        return module

    def invoke(self, reference, item, parent):
        child = self.composite(reference)
        identity = tuple(reference)
        stack = getattr(parent,"segment_stack",())
        if identity in stack:
            raise ValidationError("Recursive segment invocation is unsupported")
        context = SimpleNamespace(
            daily_db=getattr(parent,"daily_db",None),memory=getattr(parent,"memory",None),
            segments=self,segment_stack=(*stack,identity),
        )
        return run(self.registry,child.graph,grants=self.grants,context=context,
                   external={"item":item},input_ports=child.manifest.inputs,include_trace_values=False,
                   allowed_effects=self.allowed_child_effects)


def bytes_json(value):
    return len(canonical(value).encode("utf-8"))


def plan(inputs, config, context):
    catalogue = inputs["catalogue"]
    try:
        definitions = json.loads(config["domain_definitions"]) if config["domain_definitions"] else context.segments.store.domains()
    except ValueError as error:
        raise ValidationError("Domain definitions must be valid JSON") from error
    validate_domains(definitions)
    selected = {name.strip() for name in config["domains"].split(",") if name.strip()}
    if not definitions:
        raise ValidationError("Configure at least one memory domain")
    tags = {tag.strip().casefold() for tag in config["tags"].split(",") if tag.strip()}
    unknown = selected - {item["id"] for item in definitions}
    if unknown:
        raise ValidationError("One or more selected domains are unavailable")
    if not selected and tags:
        selected = {item["id"] for item in definitions if tags.intersection(tag.casefold() for tag in item.get("tags",[]))}
        if not selected:
            raise ValidationError("No configured domains match the requested tags")
    entries, dependencies, unmatched = [], [], []
    covered = set()
    for domain in definitions:
        if selected and domain["id"] not in selected:
            continue
        missing = sorted(set(domain["members"])-catalogue["members"].keys())
        unmatched.extend({"domain":domain["id"],"member":member} for member in missing)
        dependencies.extend({**link,"declared_by":domain["id"]} for link in domain.get("dependencies",[]))
        members = sorted(set(domain["members"]) & catalogue["members"].keys())
        covered.update(members)
        size = domain.get("page_members",config["page_members"])
        if type(size) is not int or size < 1:
            raise ValidationError("Domain page size must be a positive integer")
        maximum = domain.get("max_records",config["max_records"])
        if type(maximum) is not int or maximum < 1:
            raise ValidationError("Domain retrieval limit must be a positive integer")
        reference = domain.get("workflow",[config["workflow"],config["version"]])
        child = context.segments.composite(reference)
        page, rows, pages = [], 0, []
        for member in members:
            count = len(catalogue["members"][member])
            if page and (len(page) >= size or rows + count > maximum):
                pages.append(page)
                page, rows = [], 0
            page.append(member)
            rows += count
        if page:
            pages.append(page)
        for index, identifiers in enumerate(pages,1):
            entries.append({"key":f"{domain['id']}/{index}","domain":domain["id"],"page":index,
                "dataset":catalogue["dataset"],"parameters":catalogue["parameters"],
                "domain_settings":domain.get("settings",{}),
                "members":identifiers,"refs":[ref for member in identifiers for ref in catalogue["members"][member]],
                "workflow":reference,"revision_hash":digest(child.graph),"max_records":maximum,
                "max_context_bytes":domain.get("max_context_bytes",config["max_context_bytes"])})
    return {"plan":{"items":entries,"omitted_members":sorted(catalogue["members"].keys()-covered),
                    "domains_selected":sorted(selected or {item["id"] for item in definitions}),
                    "source":catalogue["source"],"dependencies":dependencies,"unmatched_members":unmatched}}


def invocation(inputs, config, context):
    if not hasattr(context,"segments"):
        raise ValidationError("The host has no segment runtime")
    outcome = context.segments.invoke([config["workflow"],config["version"]],inputs["item"],context)
    if outcome["status"] != "completed":
        raise ValidationError("Subworkflow did not complete")
    return {"stage":outcome["outputs"]["stage"]}


def iterate(inputs, config, context):
    runtime = context.segments
    work = inputs["plan"]
    mode = getattr(runtime.processor,"identity","disabled")
    plan_id = digest({"dataset":work,"processor":mode,"scope":config["run_scope"],"effects":runtime.allowed_child_effects})
    runtime.store.prepare()

    def one(item):
        key = item["key"]
        action, value, count = runtime.store.claim(plan_id,key,config["lease_seconds"])
        if action == "reused":
            return {"key":key,"status":"reused","attempt":count,**value}
        if action == "leased":
            return {"key":key,"status":"running","attempt":count}
        if runtime.interrupt_item == key:
            # Simulate a worker that disappeared after claiming the stage.
            return {"key":key,"status":"interrupted","attempt":count}
        started = perf_counter()
        outcome = runtime.invoke(item["workflow"],item,context)
        details = {"trace":[{field:step[field] for field in ("node","status","outputs","error") if field in step}
                            for step in outcome["trace"]]}
        if outcome["status"] == "completed":
            details["stage"] = outcome["outputs"]["stage"]
        details["duration_seconds"] = round(perf_counter() - started, 6)
        status = "complete" if "stage" in details else "failed"
        if not runtime.store.finish(plan_id,key,value,status,details):
            return {"key":key,"status":"lost_lease","attempt":count}
        return {"key":key,"status":status,"attempt":count,**details}

    workers = config["concurrency"]
    if workers == 1:
        items = [one(item) for item in work["items"]]
    else:
        with ThreadPoolExecutor(max_workers=min(workers,len(work["items"]) or 1)) as executor:
            items = list(executor.map(one,work["items"]))
    return {"stages":{"plan_id":plan_id,"items":items,
                      "omitted_members":work["omitted_members"],"source":work["source"],
                      "dependencies":work["dependencies"],"unmatched_members":work["unmatched_members"],
                      "complete":not work["omitted_members"] and not work["unmatched_members"] and all(
                          item["status"] in {"complete","reused"} for item in items)}}


def install(registry):
    for name, required in {
        "SegmentCatalogue":("dataset","members","source","parameters"),
        "SegmentItem":("key","domain","dataset","members","refs"),
        "SegmentPlan":("items","omitted_members","source"),
        "SegmentResult":("key","metrics","data"),
        "SegmentResults":("items","plan_id","complete"),
    }.items():
        registry.register_type(name,lambda value,required=required:isinstance(value,dict) and
                               all(key in value for key in required),{"type":"object","required":list(required)})
    def positive(default):
        return {"type":"integer","default":default,"minimum":1}
    def string(default):
        return {"type":"string","default":default}
    register(registry,"domains.plan","Select and page memory domains","layers",plan,
             inputs={"catalogue":Port("SegmentCatalogue")},outputs={"plan":Port("SegmentPlan")},
             config={"domains":string(""),"tags":string(""),"domain_definitions":string(""),"workflow":string(""),"version":positive(1),
                     "page_members":positive(10),"max_records":positive(40),"max_context_bytes":positive(28000)},
             permissions=("segments.run",),intended_use="Select configured domains and split canonical members into pages.",
             guarantees="Reports uncovered members and pins each child workflow version.",
             limitations="The host provides domain definitions and a canonical catalogue.")
    register(registry,"workflows.invoke","Invoke a subordinate workflow","▱",invocation,
             inputs={"item":Port("SegmentItem")},outputs={"stage":Port("SegmentResult")},
             config={"workflow":string(""),"version":positive(1)},permissions=("segments.run",),
             intended_use="Run one registered composite with a scoped input.",
             guarantees="Checks typed inputs and host permissions.",limitations="Effects require a separate trusted host grant.")
    register(registry,"workflows.iterate","Run and checkpoint stages","⑂",iterate,
             inputs={"plan":Port("SegmentPlan")},outputs={"stages":Port("SegmentResults")},
             config={"concurrency":positive(1),"lease_seconds":positive(300),"run_scope":string("default")},
             permissions=("segments.run",),intended_use="Execute a resumable pass across domain pages.",
             guarantees="Does not reprocess successful stages in the same plan.",
             limitations="An interrupted invocation may be retried after its lease expires.")
