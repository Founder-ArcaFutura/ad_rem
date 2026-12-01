"""Starter memory modules, shared by the bundled workflow templates."""
from .core import Manifest, Module, Port, Registry


def register(registry, id, label, icon, execute=None, *, graph=None, inputs=None, outputs=None,
             config=None, permissions=(), intended_use, guarantees, limitations, example=None):
    registry.register(Module(Manifest(
        id=id, version=1, label=label, icon=icon, description=label,
        intended_use=intended_use, preconditions=("Provide authorized sources for this scope.",) if permissions else (),
        guarantees=(guarantees,), limitations=(limitations,), examples=(example or {},),
        inputs=inputs or {}, outputs=outputs or {}, configuration=config or {}, permissions=permissions,
    ), execute, graph))


def scope(inputs, settings, store):
    return {"front": settings["front"]}


def commitments(inputs, settings, store):
    items = store.get_front_context(inputs["front"])["open_commitments"]
    return {"batch": {"coverage": "exhaustive", "scope": inputs["front"], "records": items}}


def packet(inputs, settings, store):
    return {"context": {
        "task": "briefing", "scope": inputs["batch"]["scope"],
        "coverage": "exhaustive", "records": inputs["batch"]["records"],
        "why": "Open commitments in the selected front, regardless of age.",
    }}


def search(inputs, settings, store):
    query = settings["query"].casefold()
    rows = store.db.execute(
        "SELECT summary, source_ref FROM evidence WHERE front = ? ORDER BY position, id",
        (inputs["front"],),
    )
    matches = sorted(
        (dict(row) for row in rows if query in row["summary"].casefold()),
        key=lambda row: (-row["summary"].casefold().count(query), row["source_ref"]),
    )
    return {"batch": {"coverage": "ranked", "scope": inputs["front"], "records": matches}}


def branch(inputs, settings, store):
    batch = inputs["batch"]
    return {"matches" if batch["records"] else "empty": batch}


def research_packet(inputs, settings, store):
    batch = inputs.get("matches") or inputs["empty"]
    return {"context": {
        "task": "research", "scope": batch["scope"], "coverage": "ranked",
        "records": batch["records"], "why": "Ranked matches from captured evidence.",
        "source_index": batch.get("source_index", []),
    }}


def valid_records(value):
    return (
        isinstance(value, dict) and value.get("coverage") in {"exhaustive", "ranked"}
        and isinstance(value.get("scope"), str) and isinstance(value.get("records"), list)
        and all(isinstance(row, dict) and isinstance(row.get("source_ref"), str)
                for row in value["records"])
    )


def make_registry():
    registry = Registry()
    batch_fields = {
        "coverage": {"enum": ["exhaustive", "ranked"]},
        "scope": {"type": "string"},
        "records": {"type": "array", "items": {
            "type": "object", "required": ["source_ref"],
            "properties": {"source_ref": {"type": "string"}},
        }},
    }
    context_fields = {**batch_fields, "task": {"type": "string"}, "why": {"type": "string"}}
    registry.register_type("Front", lambda value: isinstance(value, str) and bool(value.strip()),
                           {"type": "string", "pattern": r"\S"})
    registry.register_type("EvidenceBatch", valid_records,
                           {"type": "object", "properties": batch_fields, "required": list(batch_fields)})
    registry.register_type("ContextPacket", lambda value: valid_records(value) and
                           isinstance(value.get("task"), str) and isinstance(value.get("why"), str),
                           {"type": "object", "properties": context_fields, "required": list(context_fields)})
    register(registry, "scope.front", "Select a front", "target", scope,
             outputs={"front": Port("Front")}, config={"front": {"type": "string", "default": "AWS"}},
             intended_use="Set the project scope before retrieval.",
             guarantees="Returns the configured front.", limitations="Does not resolve aliases.",
             example={"front": "Boardy"})
    bound = Port("EvidenceBatch", "exhaustive")
    ranked = Port("EvidenceBatch", "ranked")
    front = {"front": Port("Front")}
    register(registry, "memory.open", "Read open commitments", "list", commitments,
             inputs=front, outputs={"batch": bound}, permissions=("memory.read",),
             intended_use="Include every open obligation for one front.",
             guarantees="Exhaustive within the authorized local front.",
             limitations="Covers accepted local state only.")
    register(registry, "scope.trim", "Normalize front name", "filter",
             lambda inputs, settings, store: {"front": inputs["front"].strip()},
             inputs=front, outputs=front, intended_use="Clean the selected front before querying.",
             guarantees="Trims surrounding whitespace.", limitations="Does not resolve aliases.")
    register(registry, "memory.obligations", "Outstanding obligations", "layers", inputs=front,
             outputs={"batch": bound}, permissions=("memory.read",),
             graph={"schema_version": 1, "nodes": {
                 "normalize": {"module": ["scope.trim", 1], "inputs": {"front": ["$input", "front"]}},
                 "retrieve": {"module": ["memory.open", 1], "inputs": {"front": ["normalize", "front"]}}},
                 "outputs": {"batch": ["retrieve", "batch"]}},
             intended_use="Use as one reusable node when preparing commitments.",
             guarantees="Exhaustive within the authorized local front.",
             limitations="Pending evidence is outside this committed-state view.")
    register(registry, "context.briefing", "Assemble briefing context", "packet", packet,
             inputs={"batch": bound}, outputs={"context": Port("ContextPacket", "exhaustive")},
             intended_use="Assemble a briefing that requires full obligation coverage.",
             guarantees="Preserves all supplied obligations and source references.",
             limitations="Exhaustiveness is limited to the upstream scope.")
    register(registry, "memory.search", "Find evidence by keyword", "search", search,
             inputs=front, outputs={"batch": ranked}, permissions=("memory.read",),
             config={"query": {"type": "string", "default": "introduction"}},
             intended_use="Explore relevant source material.",
             guarantees="Ranks matching summaries with source references.",
             limitations="Keyword matches do not establish exhaustive coverage.",
             example={"query": "introduction"})
    register(registry, "route.matches", "Branch on matches", "split", branch,
             inputs={"batch": ranked},
             outputs={key: Port("EvidenceBatch", "ranked", optional=True) for key in ("matches", "empty")},
             intended_use="Separate a matching batch from an empty result.",
             guarantees="Emits one of its two outputs.", limitations="Does not assess result quality.")
    register(registry, "context.research", "Assemble research context", "packet", research_packet,
             inputs={key: Port("EvidenceBatch", "ranked", optional=True) for key in ("matches", "empty")},
             outputs={"context": Port("ContextPacket", "ranked")},
             intended_use="Join alternative search branches into portable context.",
             guarantees="Preserves source references and ranked coverage.",
             limitations="This context may omit evidence outside the query.")
    return registry
