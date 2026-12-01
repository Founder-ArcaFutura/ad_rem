"""Workspace-bound domain membership and fenced stage checkpoints."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from ad_rem_workflows.core import ValidationError
from ad_rem_workflows.service import canonical


def digest(value):
    return sha256(canonical(value).encode()).hexdigest()


def validate_domains(domains):
    if not isinstance(domains,list) or any(not isinstance(item,dict) for item in domains):
        raise ValidationError("Domain definitions must be a list of objects")
    seen = set()
    for item in domains:
        name = item.get("id")
        members = item.get("members")
        if (not isinstance(name,str) or not name.strip() or name in seen or
            not isinstance(members,list) or any(not isinstance(v,str) or not v for v in members)):
            raise ValidationError("Domains require a unique identity and a list of canonical member IDs")
        tags = item.get("tags",[])
        if not isinstance(tags,list) or any(not isinstance(tag,str) or not tag.strip() for tag in tags):
            raise ValidationError("Domain tags must be nonempty strings")
        links = item.get("dependencies",[])
        if not isinstance(links,list) or any(
            not isinstance(link,dict) or not isinstance(link.get("from"),str) or
            not isinstance(link.get("to"),str) or not isinstance(link.get("reason"),str)
            for link in links
        ):
            raise ValidationError("Domain dependencies require from, to and reason")
        seen.add(name)

@dataclass(frozen=True)
class SegmentStore:
    path: object
    workspace: str

    def connection(self, *, read_only=False):
        path = Path(self.path).resolve().as_uri() + "?mode=ro" if read_only else self.path
        db = sqlite3.connect(path,timeout=10,uri=read_only)
        db.row_factory = sqlite3.Row
        return db

    def prepare(self):
        with closing(self.connection()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS segment_domain (
                    workspace TEXT NOT NULL, domain TEXT NOT NULL, spec TEXT NOT NULL,
                    PRIMARY KEY(workspace,domain)
                );
                CREATE TABLE IF NOT EXISTS segment_stage (
                    workspace TEXT NOT NULL, plan TEXT NOT NULL, item TEXT NOT NULL,
                    status TEXT NOT NULL, fence TEXT, lease REAL, attempts INTEGER NOT NULL,
                    result TEXT, PRIMARY KEY(workspace,plan,item)
                );
                CREATE TABLE IF NOT EXISTS segment_attempt (
                    fence TEXT PRIMARY KEY, workspace TEXT NOT NULL, plan TEXT NOT NULL, item TEXT NOT NULL,
                    status TEXT NOT NULL, started REAL NOT NULL, ended REAL, result TEXT
                );
            """)

    def configure(self, domains):
        validate_domains(domains)
        self.prepare()
        with closing(self.connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM segment_domain WHERE workspace=?",(self.workspace,))
            db.executemany("INSERT INTO segment_domain VALUES(?,?,?)",
                           [(self.workspace,item["id"],canonical(item)) for item in domains])

    def domains(self):
        if not Path(self.path).is_file():
            return []
        with closing(self.connection(read_only=True)) as db:
            return [json.loads(row["spec"]) for row in db.execute(
                "SELECT spec FROM segment_domain WHERE workspace=? ORDER BY domain",(self.workspace,))]

    def claim(self, plan, item, lease_seconds):
        now = time.time()
        with closing(self.connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM segment_stage WHERE workspace=? AND plan=? AND item=?",
                             (self.workspace,plan,item)).fetchone()
            if row and row["status"] == "complete":
                return "reused", json.loads(row["result"]), row["attempts"]
            if row and row["status"] == "running" and row["lease"] > now:
                return "leased", None, row["attempts"]
            if row and row["status"] == "running":
                db.execute("UPDATE segment_attempt SET status='interrupted',ended=? WHERE fence=?",
                           (now,row["fence"]))
            fence = uuid4().hex
            attempt = 1 + (row["attempts"] if row else 0)
            db.execute("""INSERT INTO segment_stage VALUES (?,?,?,'running',?,?,?,NULL)
                ON CONFLICT(workspace,plan,item) DO UPDATE SET status='running',fence=excluded.fence,
                    lease=excluded.lease,attempts=excluded.attempts,result=NULL""",
                (self.workspace,plan,item,fence,now+lease_seconds,attempt))
            db.execute("INSERT INTO segment_attempt VALUES (?,?,?,?,'running',?,NULL,NULL)",
                       (fence,self.workspace,plan,item,now))
            return "claimed", fence, attempt

    def finish(self, plan, item, fence, status, result):
        with closing(self.connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            value = canonical(result)
            count = db.execute("""UPDATE segment_stage SET status=?,result=?,lease=NULL
                WHERE workspace=? AND plan=? AND item=? AND fence=? AND status='running'""",
                (status,value,self.workspace,plan,item,fence)).rowcount
            if count != 1:
                return False
            db.execute("UPDATE segment_attempt SET status=?,ended=?,result=? WHERE fence=?",
                       (status,time.time(),value,fence))
            return True

    def attempts(self, plan):
        with closing(self.connection()) as db:
            return [{k:row[k] for k in ("item","status","started","ended")} for row in db.execute(
                "SELECT item,status,started,ended FROM segment_attempt WHERE workspace=? AND plan=? ORDER BY rowid",
                (self.workspace,plan))]
