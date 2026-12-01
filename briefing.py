"""Versioned Project Briefing definitions and their read-only executor."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path

from ad_rem import Store, WorkflowError, replay


FIXTURE_DAY = date(2026, 11, 30)
WORKFLOW_ID = "project-briefing"
SCHEMA = """
CREATE TABLE IF NOT EXISTS briefing_workflow_versions (
    workflow_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    definition TEXT NOT NULL,
    PRIMARY KEY (workflow_id, version)
);
CREATE TABLE IF NOT EXISTS briefing_source_dates (
    evidence_id INTEGER PRIMARY KEY REFERENCES evidence(id),
    observed_on TEXT NOT NULL
);
"""


class VersionConflict(WorkflowError):
    """The workflow was saved from another editor window."""


class Node(StrEnum):
    OPEN = "open_commitments"
    RECENT = "recent_activity"
    ASSEMBLE = "assemble_briefing"


NODES = tuple(Node)
NODE_LABELS = {
    Node.OPEN: "Open commitments",
    Node.RECENT: "Recent activity",
    Node.ASSEMBLE: "Assemble briefing",
}


@dataclass(frozen=True)
class Briefing:
    version: int
    recent_days: int
    nodes: tuple[Node, ...] = NODES

    def __post_init__(self):
        if type(self.recent_days) is not int or not 1 <= self.recent_days <= 365:
            raise WorkflowError("Enter an activity window from 1 to 365 days.")
        if self.nodes != NODES:
            raise WorkflowError("The briefing requires both retrieval steps before assembly.")

    def definition(self) -> str:
        return json.dumps({
            "schema_version": 1,
            "nodes": [
                {"type": node, **({"days": self.recent_days} if node == Node.RECENT else {})}
                for node in self.nodes
            ],
        })

    @classmethod
    def from_definition(cls, version: int, definition: str) -> "Briefing":
        data = json.loads(definition)
        if data.get("schema_version") != 1:
            raise WorkflowError("This workflow definition uses an unsupported schema.")
        records = data["nodes"]
        nodes = tuple(Node(record["type"]) for record in records)
        days = next((record.get("days") for record in records if record["type"] == Node.RECENT), None)
        return cls(version, days, nodes)


def connect(path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(db: sqlite3.Connection) -> None:
    existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if existing and "briefing_workflow_versions" not in existing:
        raise WorkflowError("Choose a new database file for the briefing demo.")
    store = Store(db)
    db.executescript(SCHEMA)
    if db.execute("SELECT 1 FROM briefing_workflow_versions").fetchone():
        return
    template = Path(__file__).with_name("project-briefing.json").read_text(encoding="utf-8")
    initial = Briefing.from_definition(1, template)
    replay(store)
    with db:
        db.executemany(
            """INSERT OR IGNORE INTO briefing_source_dates
               SELECT id, ? FROM evidence WHERE front = ? AND source_id = ?""",
            [
                ("2026-10-08", "AWS", "aws-case"),
                ("2026-11-26", "NED Assurance", "ned-acceptance"),
                ("2026-11-29", "Boardy", "boardy-intro"),
            ],
        )
        db.execute(
            "INSERT OR IGNORE INTO briefing_workflow_versions VALUES (?, ?, ?)",
            (WORKFLOW_ID, 1, initial.definition()),
        )


def get_workflow(db: sqlite3.Connection) -> Briefing:
    row = db.execute(
        """SELECT version, definition FROM briefing_workflow_versions
           WHERE workflow_id = ? ORDER BY version DESC LIMIT 1""",
        (WORKFLOW_ID,),
    ).fetchone()
    return Briefing.from_definition(row["version"], row["definition"])


def save_workflow(db: sqlite3.Connection, draft: Briefing) -> Briefing:
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = get_workflow(db)
        if current.version != draft.version:
            raise VersionConflict("Another window saved this workflow. Reopen it to make your change.")
        if current.recent_days == draft.recent_days:
            return current
        saved = Briefing(current.version + 1, draft.recent_days)
        db.execute(
            "INSERT INTO briefing_workflow_versions VALUES (?, ?, ?)",
            (WORKFLOW_ID, saved.version, saved.definition()),
        )
    return saved


OPEN = """
WITH latest AS (
    SELECT e.front, v.commitment, v.owner, v.action, e.id AS evidence_id,
           e.source_ref, d.observed_on,
           ROW_NUMBER() OVER (PARTITION BY e.front, v.commitment ORDER BY v.id DESC) AS version
    FROM events v JOIN evidence e ON v.evidence_id = e.id
    LEFT JOIN briefing_source_dates d ON d.evidence_id = e.id
    WHERE v.action IN ('open', 'close')
)
SELECT front, commitment AS title, owner, evidence_id, source_ref, observed_on
FROM latest WHERE version = 1 AND action = 'open'
ORDER BY observed_on, front, title
"""

ACTIVITY = """
SELECT e.front, e.summary AS title, e.id AS evidence_id, e.source_ref, d.observed_on
FROM briefing_source_dates d JOIN evidence e ON e.id = d.evidence_id
WHERE d.observed_on BETWEEN ? AND ?
ORDER BY d.observed_on DESC, e.id
"""


def run_briefing(db: sqlite3.Connection, workflow: Briefing) -> dict:
    as_of = FIXTURE_DAY
    start = as_of - timedelta(days=workflow.recent_days - 1)
    result = {"as_of": as_of.isoformat(), "start": start.isoformat(), "trace": []}
    with db:
        db.execute("BEGIN")
        for node in workflow.nodes:
            if node == Node.OPEN:
                result[node] = [
                    {**row, "reason": "This commitment is open and has no recorded closure."}
                    for row in db.execute(OPEN)
                ]
                count = len(result[node])
            elif node == Node.RECENT:
                result[node] = [
                    {**row, "reason": f"Observed within the activity window ({start} to {as_of}, inclusive)."}
                    for row in db.execute(ACTIVITY, (start.isoformat(), as_of.isoformat()))
                ]
                count = len(result[node])
            else:
                count = len(result[Node.OPEN]) + len(result[Node.RECENT])
            result["trace"].append({"node": node, "title": NODE_LABELS[node], "count": count})
    return result


def get_source(db: sqlite3.Connection, identifier: int):
    return db.execute(
        """SELECT e.front, e.source, e.source_ref, e.summary, d.observed_on
           FROM briefing_source_dates d JOIN evidence e ON e.id = d.evidence_id
           WHERE e.id = ?""",
        (identifier,),
    ).fetchone()
