"""SQLite persistence for evidence, record history, review and intake accounting."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import sqlite3
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from .ontology import Authority, Kind, MemoryError, SourcePolicy, canonical, instant, validate_packet


MIGRATIONS = (
    (
        """CREATE TABLE memory_version (
            workspace TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
            kind TEXT NOT NULL, source TEXT NOT NULL, source_ref TEXT NOT NULL,
            evidence_id TEXT NOT NULL, recorded_at TEXT NOT NULL, occurred_at TEXT NOT NULL,
            valid_from TEXT NOT NULL, valid_until TEXT, expires_at TEXT, payload TEXT NOT NULL,
            PRIMARY KEY (workspace, id, revision)
        )""",
        """CREATE TABLE memory_review (
            workspace TEXT NOT NULL, id TEXT NOT NULL, digest TEXT NOT NULL, reviewer TEXT NOT NULL,
            PRIMARY KEY (workspace, id)
        )""",
        """CREATE TABLE memory_receipt (
            workspace TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
            position INTEGER NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY (workspace, source, source_id), UNIQUE(workspace, source, position)
        )""",
        """CREATE TABLE memory_checkpoint (
            workspace TEXT NOT NULL, source TEXT NOT NULL, position INTEGER NOT NULL,
            PRIMARY KEY (workspace, source)
        )""",
    ),
    ("CREATE INDEX memory_history ON memory_version(workspace, recorded_at, id, revision)",),
    ("""CREATE TABLE memory_inbox (
        workspace TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT NOT NULL,
        position INTEGER NOT NULL, evidence TEXT NOT NULL, expires_at TEXT,
        PRIMARY KEY (workspace, source, source_id), UNIQUE(workspace, source, position)
    )""",),
    ("""ALTER TABLE memory_review ADD COLUMN approved_payload TEXT""",),
    ("""CREATE TABLE memory_expired (
        workspace TEXT NOT NULL, source TEXT NOT NULL, identity_hash TEXT NOT NULL, position INTEGER NOT NULL,
        PRIMARY KEY(workspace,source,identity_hash), UNIQUE(workspace,source,position)
    )""",),
    ("""CREATE TABLE memory_erased_version (
        workspace TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, recorded_at TEXT NOT NULL,
        PRIMARY KEY(workspace,id,revision)
    )""",),
)


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        migrate(db)
    except Exception:
        db.close()
        raise
    return db


def migrate(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        role = db.execute("PRAGMA application_id").fetchone()[0]
        current = db.execute("PRAGMA user_version").fetchone()[0]
        if role not in (0, 0x4144524D) or current > len(MIGRATIONS):
            raise MemoryError("Database is not a supported Ad Rem memory store")
        if role == 0 and (current or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()):
            raise MemoryError("Choose a separate memory database file")
        db.execute("PRAGMA application_id = 1094996557")
        for index in range(current, len(MIGRATIONS)):
            for statement in MIGRATIONS[index]:
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {index + 1}")


def stamp(time):
    return instant(time.isoformat())


def stable_id(*parts):
    return str(uuid5(NAMESPACE_URL, "ad-rem:" + canonical(parts)))


class MemoryRepository(Protocol):
    def stage(self, authority: Authority, evidence: dict) -> None: ...
    def capture(self, authority: Authority, source: str, source_id: str) -> dict: ...
    def review(self, authority: Authority, packet: dict) -> str: ...
    def approved_packet(self, authority: Authority, token: str) -> dict: ...
    def persist(self, authority: Authority, packet: dict, token: str) -> dict: ...
    def records(self, authority: Authority, *, known_at=None, valid_at=None) -> list[dict]: ...


@dataclass
class SQLiteMemory:
    db: sqlite3.Connection
    policies: dict[str, SourcePolicy]
    clock: object = lambda: datetime.now(timezone.utc)

    def check_source(self, authority, source):
        if source not in authority.sources or source not in self.policies:
            raise MemoryError("Source is outside the authorized workspace scope")

    def stage(self, authority, evidence):
        authority.require("memory.stage")
        validate_packet({"evidence": evidence, "records": []})
        source, source_id = evidence["source"], evidence["source_id"]
        self.check_source(authority, source)
        payload = canonical(evidence)
        policy = self.policies[source]
        expires = stamp(self.clock() + timedelta(days=policy.retention_days)) if policy.retention_days else None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.expired_identity(authority.workspace, source, source_id):
                raise MemoryError("This source identity has expired")
            existing = self.db.execute(
                "SELECT evidence FROM memory_inbox WHERE workspace=? AND source=? AND source_id=?",
                (authority.workspace, source, source_id),
            ).fetchone()
            if existing:
                if existing["evidence"] != payload:
                    raise MemoryError("This source identity was already staged with different evidence")
                return
            if self.db.execute("SELECT 1 FROM memory_expired WHERE workspace=? AND source=? AND position=?",
                               (authority.workspace,source,evidence["position"])).fetchone():
                raise MemoryError("This queue position already has an expiration disposition")
            try:
                self.db.execute("INSERT INTO memory_inbox VALUES (?, ?, ?, ?, ?, ?)",
                                (authority.workspace, source, source_id, evidence["position"], payload, expires))
            except sqlite3.IntegrityError as exc:
                raise MemoryError("This source queue position was already staged") from exc

    def import_batch(self, authority, source, rows):
        authority.require("memory.stage")
        self.check_source(authority, source)
        now = self.clock()
        policy = self.policies[source]
        expires = stamp(now + timedelta(days=policy.retention_days)) if policy.retention_days else None
        accepted = []
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            position = self.db.execute(
                """SELECT COALESCE(MAX(position),0) FROM (
                     SELECT position FROM memory_inbox WHERE workspace=? AND source=?
                     UNION ALL SELECT position FROM memory_expired WHERE workspace=? AND source=?
                   )""", (authority.workspace,source,authority.workspace,source),
            ).fetchone()[0]
            for raw in rows:
                identity = raw["source_id"]
                old = self.db.execute(
                    "SELECT position,evidence FROM memory_inbox WHERE workspace=? AND source=? AND source_id=?",
                    (authority.workspace,source,identity),
                ).fetchone()
                candidate = {**raw,"source":source,"position":old["position"] if old else position+1}
                if not candidate.get("occurred_at"):
                    candidate["occurred_at"] = json.loads(old["evidence"])["occurred_at"] if old else stamp(now)
                validate_packet({"evidence":candidate,"records":[]})
                if old:
                    if canonical(candidate) != old["evidence"]:
                        raise MemoryError("This source identity already belongs to different evidence")
                    accepted.append({"source_id":identity,"position":old["position"],"status":"duplicate"})
                    continue
                if self.expired_identity(authority.workspace, source, identity):
                    accepted.append({"source_id":identity,"status":"expired"})
                    continue
                position += 1
                self.db.execute("INSERT INTO memory_inbox VALUES (?,?,?,?,?,?)",
                                (authority.workspace,source,identity,position,canonical(candidate),expires))
                accepted.append({"source_id":identity,"position":position,"status":"staged"})
        return accepted

    def expired_identity(self, workspace, source, identity):
        return self.db.execute(
            "SELECT 1 FROM memory_expired WHERE workspace=? AND source=? AND identity_hash=?",
            (workspace,source,sha256(identity.encode()).hexdigest()),
        ).fetchone() is not None

    def purge_expired(self, authority, *, compact=False):
        authority.require("memory.purge")
        now = stamp(self.clock())
        # The operator initiates purging. Expired queue items get an explicit policy disposition.
        self.db.execute("PRAGMA secure_delete = ON")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            count = 0
            for source in authority.sources.intersection(self.policies):
                expired = self.db.execute(
                    "SELECT source_id,position FROM memory_inbox WHERE workspace=? AND source=? AND expires_at<=?",
                    (authority.workspace,source,now),
                ).fetchall()
                for item in expired:
                    self.db.execute("INSERT INTO memory_expired VALUES (?,?,?,?)",
                                    (authority.workspace,source,sha256(item["source_id"].encode()).hexdigest(),
                                     item["position"]))
                    self.db.execute("""DELETE FROM memory_review WHERE workspace=?
                        AND json_extract(approved_payload,'$.source')=?
                        AND json_extract(approved_payload,'$.source_id')=?""",
                        (authority.workspace,source,item["source_id"]))
                    count += self.db.execute(
                        "DELETE FROM memory_inbox WHERE workspace=? AND source=? AND source_id=?",
                        (authority.workspace,source,item["source_id"]),
                    ).rowcount
                self.db.execute("""INSERT INTO memory_erased_version
                    SELECT workspace,id,revision,recorded_at FROM memory_version
                    WHERE workspace=? AND source=? AND expires_at<=?""",(authority.workspace,source,now))
                self.db.execute("DELETE FROM memory_version WHERE workspace=? AND source=? AND expires_at<=?",
                                (authority.workspace,source,now))
                checkpoint = self.db.execute("SELECT position FROM memory_checkpoint WHERE workspace=? AND source=?",
                                             (authority.workspace,source)).fetchone()
                prior = position = checkpoint["position"] if checkpoint else 0
                for row in self.db.execute(
                    "SELECT position FROM memory_expired WHERE workspace=? AND source=? AND position>? ORDER BY position",
                    (authority.workspace,source,prior),
                ):
                    if row["position"] != position + 1:
                        break
                    position += 1
                if position > prior:
                    self.db.execute("""INSERT INTO memory_checkpoint VALUES (?,?,?)
                        ON CONFLICT(workspace,source) DO UPDATE SET position=excluded.position""",
                        (authority.workspace,source,position))
        if compact:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.execute("VACUUM")
        return {"expired_inbox_rows":count,"compacted":compact}

    def inbox(self, authority, source, source_id):
        self.check_source(authority, source)
        row = self.db.execute(
            "SELECT evidence, expires_at FROM memory_inbox WHERE workspace=? AND source=? AND source_id=?",
            (authority.workspace, source, source_id),
        ).fetchone()
        if row is None or (row["expires_at"] and row["expires_at"] <= stamp(self.clock())):
            raise MemoryError("Evidence is unavailable in the authorized inbox")
        return row

    def capture(self, authority, source, source_id):
        authority.require("memory.form")
        return json.loads(self.inbox(authority, source, source_id)["evidence"])

    def review(self, authority, packet):
        authority.require("memory.review")
        validate_packet(packet)
        evidence = packet["evidence"]
        if self.inbox(authority, evidence["source"], evidence["source_id"])["evidence"] != canonical(evidence):
            raise MemoryError("Review must refer to the staged source evidence")
        token = uuid4().hex
        with self.db:
            self.db.execute(
                "INSERT INTO memory_review VALUES (?, ?, ?, ?, ?)",
                (authority.workspace, token, self.digest(packet), authority.actor,
                 canonical({"source": evidence["source"], "source_id": evidence["source_id"],
                            "records": packet["records"]})),
            )
        return token

    def approved_packet(self, authority, token):
        authority.require("memory.persist")
        row = self.db.execute(
            "SELECT approved_payload FROM memory_review WHERE workspace = ? AND id = ?",
            (authority.workspace, token),
        ).fetchone()
        if not row or not row["approved_payload"]:
            raise MemoryError("Approved memory packet was not found")
        approved = json.loads(row["approved_payload"])
        evidence = self.inbox(authority, approved["source"], approved["source_id"])
        return {"evidence": json.loads(evidence["evidence"]), "records": approved["records"]}

    @staticmethod
    def digest(packet):
        return sha256(canonical(packet).encode()).hexdigest()

    def persist(self, authority, packet, token):
        authority.require("memory.persist")
        validate_packet(packet)
        evidence = packet["evidence"]
        workspace, source, source_id = authority.workspace, evidence["source"], evidence["source_id"]
        self.check_source(authority, source)
        digest = self.digest(packet)
        position = evidence["position"]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            review = self.db.execute(
                "SELECT digest, reviewer FROM memory_review WHERE workspace = ? AND id = ?",
                (workspace, token),
            ).fetchone()
            if not review or review["digest"] != digest:
                raise MemoryError("Approval for this exact packet is required")
            staged = self.inbox(authority, source, source_id)
            if staged["evidence"] != canonical(evidence):
                raise MemoryError("The formation packet must preserve the staged evidence")
            receipt = self.db.execute(
                "SELECT digest, result FROM memory_receipt WHERE workspace = ? AND source = ? AND source_id = ?",
                (workspace, source, source_id),
            ).fetchone()
            if receipt:
                if receipt["digest"] != digest:
                    raise MemoryError("This source identity was already used for different evidence")
                return {**json.loads(receipt["result"]), "status": "already_applied"}

            previous = self.db.execute(
                "SELECT position FROM memory_checkpoint WHERE workspace = ? AND source = ?", (workspace, source)
            ).fetchone()
            if position != (previous["position"] if previous else 0) + 1:
                raise MemoryError("Account for the next source queue position before advancing")
            now = self.clock()
            recorded = stamp(now)
            occurred = instant(evidence["occurred_at"])
            expiry = staged["expires_at"]
            evidence_id = stable_id(workspace, source, source_id, "evidence")
            common = (workspace, source, evidence["source_ref"], evidence_id, recorded, occurred)
            self.append(common, evidence_id, 1, Kind.EVIDENCE, occurred, None, expiry,
                        {"text": evidence["text"], "source_id": source_id, "reviewer": review["reviewer"]})
            ids = []
            for record in packet["records"]:
                record_id = record.get("supersedes") or stable_id(workspace, source, source_id, "interpretation", record["key"])
                revision = 1
                record_expiry = expiry
                if "supersedes" in record:
                    old = self.latest(workspace, record_id)
                    self.require_visible(authority, old, recorded)
                    if old["kind"] != record["kind"] or old["revision"] != record["expected_revision"]:
                        raise MemoryError("The record changed or the correction changes its kind")
                    revision = old["revision"] + 1
                    limits = [value for value in (expiry, old["expires_at"]) if value is not None]
                    record_expiry = min(limits) if limits else None
                for link in record.get("links", []):
                    self.require_visible(authority, self.latest(workspace, link), recorded)
                payload = {key: record[key] for key in ("text", "attributes", "links") if key in record}
                payload["reviewer"] = review["reviewer"]
                self.append(common, record_id, revision, record["kind"],
                            instant(record["valid_from"]) if record.get("valid_from") else occurred,
                            instant(record["valid_until"]) if record.get("valid_until") else None,
                            record_expiry, payload)
                ids.append(record_id)
            result = {"status": "applied", "checkpoint": position, "evidence_id": evidence_id, "record_ids": ids}
            self.db.execute("INSERT INTO memory_receipt VALUES (?, ?, ?, ?, ?, ?)",
                            (workspace, source, source_id, position, digest, canonical(result)))
            self.db.execute(
                """INSERT INTO memory_checkpoint VALUES (?, ?, ?)
                   ON CONFLICT(workspace, source) DO UPDATE SET position = excluded.position""",
                (workspace, source, position),
            )
            return result

    def append(self, common, record_id, revision, kind, start, end, expiry, payload):
        workspace, source, ref, evidence_id, recorded, occurred = common
        self.db.execute("INSERT INTO memory_version VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (workspace, record_id, revision, kind, source, ref, evidence_id, recorded,
                         occurred, start, end, expiry, canonical(payload)))

    def latest(self, workspace, identifier):
        return self.db.execute(
            """SELECT * FROM memory_version v WHERE workspace=? AND id=? AND NOT EXISTS (
                 SELECT 1 FROM memory_erased_version erased WHERE erased.workspace=v.workspace
                 AND erased.id=v.id AND erased.revision>=v.revision
               ) ORDER BY revision DESC LIMIT 1""",
            (workspace, identifier),
        ).fetchone()

    def require_visible(self, authority, record, now):
        if record is None or record["source"] not in authority.sources or (
            record["expires_at"] is not None and record["expires_at"] <= now
        ):
            raise MemoryError("Referenced record is outside the authorized scope")

    def records(self, authority, *, known_at=None, valid_at=None):
        authority.require("memory.recall")
        now = stamp(self.clock())
        known, valid = instant(known_at) if known_at else now, instant(valid_at) if valid_at else now
        if known > now:
            raise MemoryError("The knowledge cutoff cannot be in the future")
        rows = self.db.execute(
            """WITH history AS (
                 SELECT *, ROW_NUMBER() OVER (PARTITION BY id ORDER BY revision DESC) AS latest
                 FROM memory_version WHERE workspace = ? AND recorded_at <= ?
               )
               SELECT * FROM history WHERE latest = 1 AND NOT EXISTS (
                 SELECT 1 FROM memory_erased_version erased WHERE erased.workspace=history.workspace
                 AND erased.id=history.id AND erased.revision>=history.revision AND erased.recorded_at<=?
               ) AND valid_from <= ?
                 AND (valid_until IS NULL OR ? < valid_until)
                 AND (expires_at IS NULL OR ? < expires_at)
               ORDER BY id""",
            (authority.workspace, known, known, valid, valid, now),
        )
        visible = {}
        for row in rows:
            if row["source"] in authority.sources and row["source"] in self.policies:
                record = dict(row)
                for key in ("workspace", "latest", "expires_at"):
                    del record[key]
                payload = json.loads(record.pop("payload"))
                visible[record["id"]] = {**record, **payload}
        return [record for record in visible.values()
                if record["evidence_id"] in visible
                and all(link in visible for link in record.get("links", ())) ]
