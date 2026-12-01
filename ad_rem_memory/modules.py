"""Manifest-driven formation and recall modules for the workflow registry."""
from dataclasses import dataclass

from ad_rem_workflows.core import Manifest, Module, Port, ValidationError
from .ontology import Kind, MemoryError, validate_packet


@dataclass
class WorkflowContext:
    fixture: object
    memory: object

    @property
    def db(self):
        return self.fixture.db

    def get_front_context(self, front):
        return self.fixture.get_front_context(front)


def capture(inputs, config, service):
    return {"evidence": service.repository.capture(service.authority, config["source"], config["source_id"])}


def classify(inputs, config, service):
    packet = service.classify(inputs["evidence"], config["kind"])
    for item in packet["records"]:
        if item["kind"] == Kind.COMMITMENT and config["owner"]:
            item["attributes"] = {"status": "open", "owner": config["owner"], **item.get("attributes", {})}
    return {"packet": packet}


def packet_for_review(inputs, config, service):
    validate_packet(inputs["packet"])
    return {"packet": inputs["packet"]}


def commit(inputs, config, service):
    token = config["approval"]
    packet = service.repository.approved_packet(service.authority, token)
    return {"receipt": service.persist(packet, token)}


def intent(inputs, config, service):
    return {"intent": {key: value for key, value in config.items() if value}}


def retrieve(strategy, coverage):
    def execute(inputs, config, service):
        intent = inputs["intent"]
        return {"batch": {"records": service.recall(strategy, intent),
                          "scope": service.authority.workspace, "coverage": coverage}}
    return execute


def assemble(inputs, config, service):
    return {"context": {**inputs["batch"], "task": config["task"], "why": config["reason"]}}


def install(registry):
    def add(id, label, icon, handler, *, inputs=None, outputs=None, settings=None, permission,
            intent, promise, limit, effect="read_only"):
        def execute(values, config, context):
            if not hasattr(context, "memory"):
                raise ValidationError("An authorized memory service is required")
            try:
                return handler(values, config, context.memory)
            except MemoryError as error:
                raise ValidationError(str(error)) from error

        registry.register(Module(Manifest(
            id=id, version=1, label=label, icon=icon, description=label,
            intended_use=intent, preconditions=("Use an authorized memory workspace.",),
            guarantees=(promise,), limitations=(limit,), examples=(settings or {},),
            inputs=inputs or {}, outputs=outputs or {}, configuration=settings or {},
            permissions=(permission,), effect=effect,
        ), execute))

    for name, required in {
        "CapturedEvidence": ["source", "source_id", "text", "position", "occurred_at", "source_ref"],
        "FormationPacket": ["evidence", "records"],
        "MemoryIntent": [],
        "MemoryReceipt": ["status", "checkpoint", "evidence_id", "record_ids"],
    }.items():
        registry.register_type(name, lambda value, required=required: isinstance(value, dict) and
                               all(key in value for key in required),
                               {"type": "object", "required": required})

    def field(default="", **extra):
        return {"type": "string", "default": default, **extra}

    evidence = {"evidence": Port("CapturedEvidence")}
    packet = {"packet": Port("FormationPacket")}
    request = {"intent": Port("MemoryIntent")}
    add("source.inbox", "Acquire staged evidence", "inbox", capture, outputs=evidence,
        settings={"source": field("manual"), "source_id": field("observatory-note")},
        permission="memory.form", intent="Read previously staged evidence by source identity.",
        promise="Preserves source identity and provenance.",
        limit="Only authorized inbox records are available.")
    add("classify.memory", "Classify memory", "tag", classify, inputs=evidence, outputs=packet,
        settings={"kind": field("claim", enum=["auto", *[kind for kind in Kind if kind != Kind.EVIDENCE]]),
                  "owner": field()},
        permission="memory.form", intent="Suggest an ontology record using the configured classifier.",
        promise="Keeps evidence alongside the proposal.", limit="Proposals require review.")
    add("memory.resolve_entity", "Resolve entity references", "target",
        lambda inputs, config, service: {"packet": service.resolve(inputs["packet"])},
        inputs=packet, outputs=packet, permission="memory.recall",
        intent="Resolve explicitly named entities before review.",
        promise="Links a unique accessible exact match.", limit="Ambiguous names remain candidates.")
    add("validate.formation", "Prepare for human review", "check", packet_for_review,
        inputs=packet, outputs=packet, permission="memory.form",
        intent="Validate a packet before presenting it for approval.",
        promise="Checks the ontology and provenance fields.",
        limit="Validation does not issue approval.")
    add("persist.approved", "Persist reviewed memory", "⇥", commit, outputs={"receipt": Port("MemoryReceipt")},
        settings={"approval": field()}, permission="memory.persist", effect="memory.persist",
        intent="Commit an independently approved packet.",
        promise="Writes versions and checkpoint atomically; exact retries return the prior receipt.",
        limit="Requires an operator-issued approval for this workspace and packet.")
    add("scope.memory_intent", "Set recall intent", "target", intent, outputs=request,
        settings={"kind": field("", enum=["", *Kind]), "query": field(),
                  "record_id": field(), "known_at": field(), "valid_at": field()},
        permission="memory.recall", intent="Define task-specific recall criteria.",
        promise="Makes kind and time filters explicit.", limit="Uses provided intent settings.")
    for strategy, coverage in (("structured", "exhaustive"), ("lexical", "ranked"),
                               ("relationship", "ranked"), ("semantic", "ranked")):
        add(f"memory.recall_{strategy}", f"{strategy.title()} memory recall", "search",
            retrieve(strategy, coverage), inputs=request, outputs={"batch": Port("EvidenceBatch", coverage)},
            permission="memory.recall", intent=f"Retrieve memory through the {strategy} adapter.",
            promise=f"Returns {coverage} results with source references.",
            limit="Semantic recall requires an operator-configured provider." if strategy == "semantic"
                  else "Results are bounded by the authorized workspace and source scope.")
    add("context.memory", "Assemble memory context", "packet", assemble,
        inputs={"batch": Port("EvidenceBatch")}, outputs={"context": Port("ContextPacket")},
        settings={"task": field("memory recall"), "reason": field("Selected for this task.")},
        permission="memory.recall", intent="Produce a portable context packet with provenance.",
        promise="Preserves scope, coverage and evidence links.",
        limit="Inherits the upstream coverage.")
