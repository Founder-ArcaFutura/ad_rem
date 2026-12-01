"""Ad Rem's local Stateboard replay and context workflow."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY,
    front TEXT NOT NULL,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position > 0),
    summary TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    UNIQUE (front, source, source_id),
    UNIQUE (front, source, position)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    front TEXT NOT NULL,
    source TEXT NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (front, source)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    evidence_id INTEGER NOT NULL UNIQUE REFERENCES evidence(id),
    action TEXT NOT NULL CHECK (action IN ('open', 'close', 'reviewed')),
    commitment TEXT,
    owner TEXT
);
CREATE TABLE IF NOT EXISTS batches (
    front TEXT NOT NULL,
    source TEXT NOT NULL,
    through_position INTEGER NOT NULL,
    request_hash TEXT NOT NULL,
    PRIMARY KEY (front, source, through_position)
);
"""


class WorkflowError(ValueError):
    """An input or state conflict that prevents the workflow from completing."""


class Action(StrEnum):
    OPEN = "open"
    CLOSE = "close"
    REVIEWED = "reviewed"


@dataclass(frozen=True)
class Evidence:
    front: str
    source: str
    source_id: str
    position: int
    summary: str
    source_ref: str


@dataclass(frozen=True)
class Decision:
    source_id: str
    action: Action
    commitment: str | None = None
    owner: str | None = None

    def __post_init__(self):
        if not isinstance(self.action, Action):
            raise WorkflowError("Select a supported disposition.")
        if self.action == Action.REVIEWED and (self.commitment or self.owner):
            raise WorkflowError("A reviewed item cannot change a commitment.")
        if self.action != Action.REVIEWED and not (self.commitment or "").strip():
            raise WorkflowError("A state change requires a commitment name.")
        if self.action == Action.OPEN and not (self.owner or "").strip():
            raise WorkflowError("An open commitment requires an owner.")
        if self.action == Action.CLOSE and self.owner is not None:
            raise WorkflowError("A closure does not assign an owner.")


class ContextStep(StrEnum):
    CHECKPOINTS = "checkpoints"
    COMMITMENTS = "open_commitments"
    EVIDENCE = "pending_evidence"


CONTEXT_WORKFLOW = tuple(ContextStep)

OPEN_COMMITMENTS = """
WITH latest AS (
    SELECT e.front, v.action, v.commitment, v.owner, e.source_ref,
           ROW_NUMBER() OVER (PARTITION BY e.front, v.commitment ORDER BY v.id DESC) AS version
    FROM events v JOIN evidence e ON v.evidence_id = e.id
    WHERE e.front = ? AND v.action IN ('open', 'close')
)
SELECT commitment, owner, source_ref FROM latest WHERE version = 1 AND action = 'open'
"""

CONTEXT_QUERIES = {
    ContextStep.CHECKPOINTS: """
        SELECT source, position FROM checkpoints WHERE front = ? ORDER BY source
    """,
    ContextStep.COMMITMENTS: OPEN_COMMITMENTS + " ORDER BY commitment",
    ContextStep.EVIDENCE: """
        SELECT e.source, e.source_id, e.position, e.summary, e.source_ref
        FROM evidence e LEFT JOIN events v ON v.evidence_id = e.id
        WHERE e.front = ? AND v.id IS NULL ORDER BY e.source, e.position
    """,
}


class Store:
    def __init__(self, db: sqlite3.Connection, *, initialize: bool = True):
        self.db = db
        self.db.row_factory = sqlite3.Row
        if initialize:
            self.db.executescript(SCHEMA)

    def intake(self, item: Evidence) -> bool:
        """Add evidence once. Reject conflicting reuse of an identity or position."""
        values = tuple(asdict(item).values())
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            existing = self.db.execute(
                "SELECT front, source, source_id, position, summary, source_ref FROM evidence "
                "WHERE front = ? AND source = ? AND source_id = ?",
                (item.front, item.source, item.source_id),
            ).fetchone()
            if existing:
                if tuple(existing) == values:
                    return False
                raise WorkflowError("Evidence already exists with different details.")
            try:
                self.db.execute(
                    "INSERT INTO evidence (front, source, source_id, position, summary, source_ref) "
                    "VALUES (?, ?, ?, ?, ?, ?)", values,
                )
            except sqlite3.IntegrityError as exc:
                raise WorkflowError("Evidence requires a positive, unused queue position.") from exc
        return True

    def get_front_context(self, front: str) -> dict:
        """Assemble a consistent, read-only view and explain what each step included."""
        context = {"front": front, "workflow": "get_front_context", "version": 1}
        trace = []
        with self.db:
            self.db.execute("BEGIN")
            for step in CONTEXT_WORKFLOW:
                rows = [dict(row) for row in self.db.execute(CONTEXT_QUERIES[step], (front,))]
                context[step.value] = rows
                trace.append({"step": step.value, "included": len(rows)})
        return {**context, "trace": trace}

    def apply(
        self, front: str, source: str, *, after: int, through: int, decisions: list[Decision]
    ) -> dict:
        """Apply explicitly reviewed decisions and advance the checkpoint in one transaction."""
        if after < 0 or through <= after:
            raise WorkflowError("The batch must advance the evidence checkpoint.")
        dispositions = {decision.source_id: decision for decision in decisions}
        if len(dispositions) != len(decisions):
            raise WorkflowError("Provide one disposition per evidence item.")
        request = [after, [asdict(dispositions[key]) for key in sorted(dispositions)]]
        fingerprint = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            receipt = self.db.execute(
                "SELECT request_hash FROM batches WHERE front = ? AND source = ? AND through_position = ?",
                (front, source, through),
            ).fetchone()
            if receipt:
                if receipt["request_hash"] == fingerprint:
                    return {"status": "already_applied", "through": through}
                raise WorkflowError("This batch was already applied with different decisions.")

            checkpoint = self.db.execute(
                "SELECT position FROM checkpoints WHERE front = ? AND source = ?", (front, source)
            ).fetchone()
            if (checkpoint["position"] if checkpoint else 0) != after:
                raise WorkflowError("The checkpoint changed. Reload the current front context.")
            evidence = self.db.execute(
                "SELECT id, source_id FROM evidence WHERE front = ? AND source = ? "
                "AND position > ? AND position <= ? ORDER BY position",
                (front, source, after, through),
            ).fetchall()
            if len(evidence) != through - after or dispositions.keys() != {
                item["source_id"] for item in evidence
            }:
                raise WorkflowError("Account for every queue position and evidence item before committing.")

            active = {
                row["commitment"] for row in self.db.execute(OPEN_COMMITMENTS, (front,))
            }
            for item in evidence:
                decision = dispositions[item["source_id"]]
                if decision.action == Action.OPEN:
                    if decision.commitment in active:
                        raise WorkflowError("The commitment is already open.")
                    active.add(decision.commitment)
                if decision.action == Action.CLOSE:
                    if decision.commitment not in active:
                        raise WorkflowError("Only an open commitment can be closed.")
                    active.remove(decision.commitment)
                self.db.execute(
                    "INSERT INTO events (evidence_id, action, commitment, owner) VALUES (?, ?, ?, ?)",
                    (item["id"], decision.action, decision.commitment, decision.owner),
                )
            self.db.execute(
                "INSERT INTO checkpoints VALUES (?, ?, ?) "
                "ON CONFLICT (front, source) DO UPDATE SET position = excluded.position",
                (front, source, through),
            )
            self.db.execute(
                "INSERT INTO batches VALUES (?, ?, ?, ?)", (front, source, through, fingerprint)
            )
        return {"status": "applied", "through": through}


BOARDY = Evidence(
    "Boardy", "mail", "boardy-intro", 1, "A technical introduction to Richard arrived.",
    "fixture:nov30/boardy-introduction",
)
BOARDY_REVIEW = Decision("boardy-intro", Action.OPEN, "Assess the introduction", "Portfolio owner")


def replay(store: Store) -> dict:
    """Run a small fictionalized fixture based on the supplied reconciliation notes."""
    aws = Evidence(
        "AWS", "mail", "aws-case", 1, "An earlier AWS support case was still open.",
        "fixture:nov30/aws-case",
    )
    ned = Evidence(
        "NED Assurance", "activity-log", "ned-acceptance", 1,
        "The invitation acceptance is already recorded.", "fixture:nov30/activity-log/617",
    )
    store.intake(aws)
    store.apply("AWS", "mail", after=0, through=1, decisions=[
        Decision("aws-case", Action.OPEN, "Follow up on the unresolved support case", "Portfolio owner"),
    ])
    store.intake(ned)
    store.apply(
        "NED Assurance", "activity-log", after=0, through=1,
        decisions=[Decision("ned-acceptance", Action.REVIEWED)],
    )
    ned_added_again = store.intake(ned)
    store.intake(BOARDY)
    before = store.get_front_context("Boardy")
    first = store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
    retry = store.apply("Boardy", "mail", after=0, through=1, decisions=[BOARDY_REVIEW])
    return {
        "fixture": "nov30",
        "ned_duplicate_inserted": ned_added_again,
        "boardy_before": before,
        "boardy_commit": first,
        "boardy_retry": retry,
        "boardy_after": store.get_front_context("Boardy"),
        "aws_context": store.get_front_context("AWS"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    demo = commands.add_parser("replay", help="Run the November 30 replay fixture.")
    demo.add_argument("--db", type=Path, help="Persist the fixture in a new database file.")
    context = commands.add_parser("context", help="Read context for one named front.")
    context.add_argument("--db", type=Path, required=True)
    context.add_argument("--front", required=True)
    args = parser.parse_args()

    try:
        if args.command == "replay":
            if args.db:
                args.db.touch(exist_ok=False)
            with closing(sqlite3.connect(args.db or ":memory:")) as db:
                result = replay(Store(db))
        else:
            with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                result = Store(db, initialize=False).get_front_context(args.front)
    except (OSError, sqlite3.Error, WorkflowError) as exc:
        parser.exit(1, f"ad_rem: {exc}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
