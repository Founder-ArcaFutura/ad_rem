"""Additional reusable modules for local workflow composition."""
from .builtins import register
from .core import Port, ValidationError


def capture(inputs, config, store):
    rows = store.get_front_context(inputs["front"])["pending_evidence"]
    return batch(inputs["front"], rows)


def batch(scope, records):
    return {"batch": {"scope": scope, "coverage": "exhaustive", "records": records}}


def transform(inputs, config, store):
    source = inputs["batch"]
    # A filtered subset carries best-effort coverage regardless of the upstream mode.
    records = [row for row in source["records"] if config["text"].casefold() in
               str(row.get("summary", row.get("commitment", ""))).casefold()]
    return {"batch": {**source, "coverage": "ranked", "records": records}}


def classify(inputs, config, store):
    source = inputs["batch"]
    records = [{**row, "category": config["category"]} for row in source["records"]]
    return {"batch": {**source, "records": records}}


def provenance(inputs, config, store):
    refs = list(dict.fromkeys(row["source_ref"] for row in inputs["batch"]["records"]))
    return {"references": refs}


def require_records(inputs, config, store):
    source = inputs["batch"]
    if not source["records"]:
        raise ValidationError("This workflow expected at least one source record")
    return {"batch": source}


def deliver(inputs, config, store):
    return {"delivery": inputs["context"]}


def install(registry):
    registry.register_type("SourceReferences", lambda refs: isinstance(refs, list) and
                           all(isinstance(ref, str) for ref in refs),
                           {"type": "array", "items": {"type": "string"}})
    items = {"batch": Port("EvidenceBatch")}
    front = {"front": Port("Front")}
    register(registry, "source.pending", "Read queued evidence", "inbox", capture,
             inputs=front, outputs={"batch": Port("EvidenceBatch", "exhaustive")},
             permissions=("memory.read",), intended_use="Acquire pending local evidence by front.",
             guarantees="Includes all pending records in the local queue.",
             limitations="Reads the fixture queue without contacting external sources.")
    register(registry, "transform.contains", "Filter by text", "filter", transform, inputs=items,
             outputs={"batch": Port("EvidenceBatch", "ranked")},
             config={"text": {"type": "string", "default": ""}},
             intended_use="Select records whose summary contains a phrase.",
             guarantees="Preserves source references.", limitations="The subset has limited coverage.")
    register(registry, "classify.label", "Assign a category", "tag", classify, inputs=items, outputs=items,
             config={"category": {"type": "string", "default": "follow-up"}},
             intended_use="Apply a known category to a selected batch.",
             guarantees="Returns one labeled record per input.", limitations="Uses a configured label.")
    register(registry, "provenance.references", "Extract source references", "sources", provenance,
             inputs=items, outputs={"references": Port("SourceReferences")},
             intended_use="List the distinct supporting sources.", guarantees="Preserves source order.",
             limitations="Source references are drawn from the input batch.")
    register(registry, "validate.records", "Require evidence", "check", require_records,
             inputs=items, outputs=items, intended_use="Require a nonempty batch before proceeding.",
             guarantees="Fails on an empty batch.", limitations="Does not verify the truth of source content.")
    packet = {"context": Port("ContextPacket")}
    register(registry, "delivery.packet", "Deliver a context packet", "send", deliver, inputs=packet,
             outputs={"delivery": Port("ContextPacket")}, intended_use="Expose prepared context as an output.",
             guarantees="Emits the packet with sources intact.", limitations="Local delivery only.")
