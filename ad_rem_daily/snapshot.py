"""Read-only worksheet snapshots kept in a dedicated pilot store."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from ad_rem_workflows.core import ValidationError
from ad_rem_workflows.service import canonical


REQUIRED = {
    "Stateboard": ("Front","State","Last Movement","Waiting On","Next Move","Not Before","Notes"),
    "Activity Log": ("Date","Front","Hyperlink / Reference / Cross Reference","Event"),
    "Daily Tasks": ("Created","Task ID","Task","Front","Status","Owner","Last Updated",
                    "Latest Update","Next Action","Not Before / Due","Source / Trigger","Notes"),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_snapshot (id TEXT PRIMARY KEY, metadata TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS daily_row (
    snapshot_id TEXT NOT NULL REFERENCES daily_snapshot(id),
    tab TEXT NOT NULL, gid INTEGER NOT NULL, row_number INTEGER NOT NULL,
    values_json TEXT NOT NULL, PRIMARY KEY(snapshot_id,tab,row_number)
);
"""


def import_snapshot(path, document):
    sheets = document["sheets"]
    for tab, headers in REQUIRED.items():
        heading = sheets[tab]["rows"][0]
        if heading["row"] != 1 or tuple(heading["values"]) != headers:
            raise ValidationError(f"Unexpected header mapping for {tab}")
    if not document["spreadsheet"].startswith("https://docs.google.com/spreadsheets/d/"):
        raise ValidationError("Expected a canonical Google Sheets URL")
    metadata = {key: document[key] for key in ("spreadsheet","created_at","modified_at","timezone")}
    identifier = sha256(canonical(document).encode()).hexdigest()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM daily_snapshot WHERE id=?",(identifier,)).fetchone():
                return identifier
            db.execute("INSERT INTO daily_snapshot VALUES (?,?)",(identifier,canonical(metadata)))
            db.executemany(
                "INSERT INTO daily_row VALUES (?,?,?,?,?)",
                [(identifier,tab,group["gid"],record["row"],canonical(record["values"]))
                 for tab,group in sheets.items() for record in group["rows"]],
            )
    return identifier


def load_snapshot(path):
    if not path:
        raise ValidationError("This service has no Stateboard pilot database configured")
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
            row = db.execute("SELECT id,metadata FROM daily_snapshot ORDER BY rowid DESC LIMIT 1").fetchone()
            if row is None:
                raise ValidationError("No Stateboard snapshot is available")
            identifier, metadata = row[0], json.loads(row[1])
            groups = {}
            for tab,gid,row_number,values in db.execute(
                "SELECT tab,gid,row_number,values_json FROM daily_row WHERE snapshot_id=? ORDER BY tab,row_number",
                (identifier,),
            ):
                groups.setdefault(tab,[]).append({"values":json.loads(values),"row":row_number,
                    "source_ref": f'{metadata["spreadsheet"]}#gid={gid}&range=A{row_number}'})
    except sqlite3.Error as error:
        raise ValidationError("Stateboard pilot snapshot could not be opened") from error
    return {"id":identifier,"metadata":metadata,"groups":groups}
