"""Shared local service for validating, approving, and running workflow proposals."""
from hashlib import sha256
import json
from uuid import uuid4

from .core import ValidationError, capabilities, run, validate


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


class WorkflowService:
    def __init__(self, db, registry, *, initialize=True):
        self.db, self.registry = db, registry
        if not initialize:
            return
        db.executescript("""
            CREATE TABLE IF NOT EXISTS workflow_versions (
                workflow TEXT NOT NULL, version INTEGER NOT NULL, graph TEXT NOT NULL,
                approved_by TEXT NOT NULL, PRIMARY KEY (workflow, version)
            );
            CREATE TABLE IF NOT EXISTS workflow_proposals (
                digest TEXT PRIMARY KEY, payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS workflow_runs (
                id TEXT PRIMARY KEY, workflow TEXT NOT NULL, version INTEGER NOT NULL,
                status TEXT NOT NULL, result TEXT
            );
        """)

    def catalog(self):
        return self.registry.catalog()

    def latest_version(self, workflow):
        return self.db.execute(
            "SELECT COALESCE(MAX(version), 0) FROM workflow_versions WHERE workflow = ?", (workflow,)
        ).fetchone()[0]

    def graph(self, workflow, version):
        saved = self.db.execute(
            "SELECT graph FROM workflow_versions WHERE workflow = ? AND version = ?", (workflow, version)
        ).fetchone()
        if not saved:
            raise ValidationError("Workflow version not found")
        return json.loads(saved[0])

    def propose(self, workflow, graph, *, base_version):
        validate(self.registry, graph)
        proposal = {"workflow": workflow, "base_version": base_version, "graph": graph}
        before = self.graph(workflow, base_version) if base_version else {"nodes": {}, "outputs": {}}
        old, new = before["nodes"], graph["nodes"]
        return {**proposal, "digest": sha256(canonical(proposal).encode()).hexdigest(),
                "permissions": sorted(capabilities(self.registry, graph)),
                "changes": {
                    "added": sorted(new.keys() - old.keys()),
                    "removed": sorted(old.keys() - new.keys()),
                    "updated": sorted(key for key in old.keys() & new.keys() if old[key] != new[key]),
                    "outputs_changed": before["outputs"] != graph["outputs"],
                }}

    def queue_proposal(self, workflow, graph, *, base_version):
        if not isinstance(workflow, str) or not workflow or type(base_version) is not int or base_version < 0:
            raise ValidationError("Invalid workflow proposal identity")
        proposal = self.propose(workflow, graph, base_version=base_version)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO workflow_proposals VALUES (?,?)",
                            (proposal["digest"], canonical(proposal)))
        return proposal

    def pending_proposals(self):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT payload FROM workflow_proposals ORDER BY rowid DESC")]

    def approve(self, workflow, graph, *, base_version, digest, operator, grants=()):
        """Call from the trusted operator boundary after presenting the proposal."""
        if not operator or not digest:
            raise ValidationError("Operator and reviewed proposal digest required")
        proposal = self.propose(workflow, graph, base_version=base_version)
        if digest != proposal["digest"] or set(proposal["permissions"]) - set(grants):
            raise ValidationError("Approval does not match the proposal or its permissions")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.latest_version(workflow) != base_version:
                raise ValidationError("Workflow changed since the proposal was created")
            version = base_version + 1
            self.db.execute("INSERT INTO workflow_versions VALUES (?, ?, ?, ?)",
                            (workflow, version, canonical(graph), operator))
            self.db.execute("DELETE FROM workflow_proposals WHERE digest = ?", (digest,))
        return version

    def execute(self, workflow, version, *, grants=(), context=None, allowed_effects=(), on_result=None):
        graph = self.graph(workflow, version)
        if capabilities(self.registry, graph) - set(grants):
            raise ValidationError("Execution requires additional permissions")
        run_id = uuid4().hex
        with self.db:
            self.db.execute("INSERT INTO workflow_runs VALUES (?, ?, ?, 'running', NULL)",
                            (run_id, workflow, version))
        try:
            result = run(self.registry, graph, grants=grants, context=context, allowed_effects=allowed_effects)
            sensitive = {"memory.form", "memory.recall", "memory.persist", "daily.read", "segments.run"} & capabilities(self.registry, graph)
            recorded = result if not sensitive else {
                "status": result["status"], "outputs": {}, "details_retained": False,
                "trace": [{"node": step["node"], "module": step["module"], "status": step["status"]}
                          for step in result["trace"]],
            }
            payload = canonical(recorded)
        except Exception:
            with self.db:
                self.db.execute("UPDATE workflow_runs SET status = 'failed' WHERE id = ?", (run_id,))
            raise
        with self.db:
            self.db.execute("UPDATE workflow_runs SET status = ?, result = ? WHERE id = ?",
                            (result["status"], payload, run_id))
        if on_result is not None:
            on_result(result)
        return run_id

    def get_run(self, run_id):
        row = self.db.execute(
            "SELECT workflow, version, status, result FROM workflow_runs WHERE id = ?", (run_id,)
        ).fetchone()
        if not row:
            raise ValidationError("Run not found")
        return {"workflow": row[0], "version": row[1], "status": row[2],
                "result": json.loads(row[3]) if row[3] else None}
