"""Policy-bound information access with replaceable classification and retrieval."""
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Protocol

from .ontology import Authority, Kind, MemoryError, text
from .storage import MemoryRepository


class Classifier(Protocol):
    def classify(self, evidence: dict, hint: str) -> dict: ...


@dataclass(frozen=True)
class LocalClassifier:
    def classify(self, evidence, hint):
        return {"key": "statement", "kind": hint, "text": evidence["text"]}


@dataclass(frozen=True)
class RemoteClassifier:
    """Operator-supplied model transport. Credentials remain with the transport."""
    request: Callable[[dict], dict]

    def classify(self, evidence, hint):
        return self.request({"text": evidence["text"], "suggested_kind": hint})


class Retrieval(Protocol):
    def __call__(self, records: list[dict], request: dict) -> list[dict]: ...


def structured(records, request):
    return [item for item in records if (
        item["kind"] != Kind.COMMITMENT or item.get("attributes", {}).get("status") == "open"
    )]


def lexical(records, request):
    terms = set(re.findall(r"\w+", request.get("query", "").casefold()))
    ranked = []
    for row in records:
        score = len(terms.intersection(re.findall(r"\w+", row["text"].casefold())))
        if score:
            ranked.append((score, row))
    return [row for _, row in sorted(ranked, key=lambda item: (-item[0], item[1]["id"]))]


def relationships(records, request):
    identifier = request.get("record_id")
    neighbors = set()
    for item in records:
        if item["kind"] == Kind.RELATIONSHIP and identifier in item.get("links", ()):
            neighbors.update(item["links"])
            neighbors.add(item["id"])
    return [item for item in records if item["id"] in neighbors and item["id"] != identifier]


@dataclass(frozen=True)
class SemanticRetriever:
    rank_ids: Callable[[str, list[tuple[str, str]]], list[str]]

    def __call__(self, records, request):
        lookup = {item["id"]: item for item in records}
        identifiers = self.rank_ids(request["query"], [(item["id"], item["text"]) for item in records])
        return [lookup[key] for key in dict.fromkeys(identifiers) if key in lookup]


@dataclass
class InformationService:
    repository: MemoryRepository
    authority: Authority
    classifier: Classifier
    strategies: dict[str, Retrieval]

    def acquire(self, evidence):
        self.authority.require("memory.form")
        source = text(evidence, "source")
        if source not in self.authority.sources:
            raise MemoryError("Source is outside the authorized workspace scope")
        return evidence

    def classify(self, evidence, hint):
        self.acquire(evidence)
        if isinstance(self.classifier, RemoteClassifier):
            self.authority.require("memory.remote_classify")
        proposal = self.classifier.classify(evidence, hint)
        return {"evidence": evidence, "records": [proposal]}

    def resolve(self, packet):
        records = self.repository.records(self.authority)
        by_name = {}
        for row in records:
            if row["kind"] == Kind.ENTITY:
                by_name.setdefault(row["text"].casefold().strip(), []).append(row["id"])
        reviewed = []
        for proposal in packet["records"]:
            proposed = dict(proposal)
            entity_name = proposed.get("attributes", {}).get("entity_name")
            if isinstance(entity_name, str):
                matches = by_name.get(entity_name.casefold().strip(), [])
                proposed["entity_resolution"] = {"name": entity_name, "candidates": matches}
                if len(matches) == 1:
                    proposed["links"] = list(dict.fromkeys([*proposed.get("links", []), matches[0]]))
            reviewed.append(proposed)
        return {**packet, "records": reviewed}

    def recall(self, strategy, request):
        records = self.repository.records(
            self.authority, known_at=request.get("known_at"), valid_at=request.get("valid_at"),
        )
        retriever = self.strategies.get(strategy)
        if retriever is None:
            raise MemoryError("This retrieval strategy is unavailable")
        if strategy == "semantic":
            self.authority.require("memory.semantic")
        # Rehydrate returned identifiers from the authorized snapshot.
        lookup = {record["id"]: record for record in records}
        found = retriever(deepcopy(records), dict(request))
        ids = dict.fromkeys(item["id"] for item in found if item["id"] in lookup)
        return [lookup[id] for id in ids if not request.get("kind") or lookup[id]["kind"] == request["kind"]]

    def persist(self, packet, token):
        return self.repository.persist(self.authority, packet, token)


def default_strategies():
    return {"structured": structured, "lexical": lexical, "relationship": relationships}
