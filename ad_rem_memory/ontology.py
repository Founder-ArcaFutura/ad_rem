"""Logical memory records and validated formation packets."""
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import json


class MemoryError(ValueError):
    pass


class Kind(StrEnum):
    EVIDENCE = "evidence"
    ENTITY = "entity"
    CLAIM = "claim"
    EVENT = "event"
    COMMITMENT = "commitment"
    RELATIONSHIP = "relationship"
    DECISION = "decision"
    PREFERENCE = "preference"
    GOAL = "goal"


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise MemoryError("Memory packets must contain JSON values") from exc


def instant(value):
    try:
        time = datetime.fromisoformat(value)
        if time.utcoffset() is None:
            raise ValueError
        return time.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (TypeError, ValueError) as exc:
        raise MemoryError("Use an ISO timestamp with a timezone") from exc


def text(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MemoryError(f"A nonempty {key} is required")
    return value.strip()


@dataclass(frozen=True)
class Authority:
    workspace: str
    actor: str
    sources: frozenset[str]
    grants: frozenset[str]

    def require(self, grant):
        if grant not in self.grants:
            raise MemoryError(f"Missing permission: {grant}")


@dataclass(frozen=True)
class SourcePolicy:
    retention_days: int | None = None

    def __post_init__(self):
        if self.retention_days is not None and (
            type(self.retention_days) is not int or self.retention_days < 1
        ):
            raise MemoryError("Retention must be a positive number of days")


def validate_packet(packet):
    if not isinstance(packet, dict) or not isinstance(packet.get("evidence"), dict):
        raise MemoryError("A formation packet requires evidence")
    source = packet["evidence"]
    for key in ("source", "source_id", "source_ref", "text"):
        text(source, key)
    instant(source.get("occurred_at"))
    position = source.get("position")
    if type(position) is not int or position < 1:
        raise MemoryError("Evidence requires a positive queue position")
    records = packet.get("records")
    if not isinstance(records, list):
        raise MemoryError("A formation packet requires reviewed records or an empty disposition")
    keys, corrections = set(), set()
    for record in records:
        if not isinstance(record, dict):
            raise MemoryError("Expected a record object")
        key = text(record, "key")
        text(record, "text")
        try:
            kind = Kind(record.get("kind"))
        except ValueError as exc:
            raise MemoryError("Unknown record kind") from exc
        if kind == Kind.EVIDENCE or key in keys:
            raise MemoryError("Use unique interpretation keys and supply evidence separately")
        keys.add(key)
        start = instant(record["valid_from"]) if record.get("valid_from") else None
        end = instant(record["valid_until"]) if record.get("valid_until") else None
        if start is not None and end is not None and start >= end:
            raise MemoryError("Validity must end after it begins")
        attrs = record.get("attributes", {})
        if not isinstance(attrs, dict):
            raise MemoryError("Record attributes must be an object")
        refs = record.get("links", [])
        if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
            raise MemoryError("Record links must be stable record identifiers")
        if kind == Kind.RELATIONSHIP and (len(set(refs)) < 2 or not text(attrs, "predicate")):
            raise MemoryError("A relationship requires a predicate and two distinct records")
        if kind == Kind.COMMITMENT:
            text(attrs, "owner")
            if attrs.get("status") not in ("open", "closed", "superseded"):
                raise MemoryError("A commitment requires an explicit lifecycle status")
        if "supersedes" in record:
            target = text(record, "supersedes")
            if target in corrections or type(record.get("expected_revision")) is not int or record["expected_revision"] < 1:
                raise MemoryError("Each correction requires a distinct target and expected revision")
            corrections.add(target)
    canonical(packet)
