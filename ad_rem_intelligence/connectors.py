"""Read-only ingestion connectors. All output enters the review inbox."""
import csv
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import PurePath

from ad_rem_memory.ontology import MemoryError, canonical


@dataclass(frozen=True)
class Connector:
    id: str
    label: str
    extensions: tuple[str, ...]
    read: object


class Connectors:
    def __init__(self):
        self.entries = {}

    def register(self, connector):
        if connector.id in self.entries:
            raise MemoryError("Connector already registered")
        self.entries[connector.id] = connector

    def catalog(self):
        return [{"id": c.id, "label": c.label, "extensions": c.extensions} for c in self.entries.values()]

    def parse(self, kind, name, content, occurred_at):
        connector = self.entries.get(kind)
        basename = PurePath(name.replace("\\","/")).name
        if connector is None or not basename or PurePath(basename).suffix.casefold() not in connector.extensions:
            raise MemoryError("File type is unsupported by this connector")
        try:
            rows = connector.read(content, basename)
            return [normalize(row, basename, occurred_at, index) for index, row in enumerate(rows, 1)]
        except (UnicodeError, ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, MemoryError):
                raise
            raise MemoryError("The import could not be parsed") from exc


def normalize(row, filename, occurred_at, index):
    if not isinstance(row, dict):
        raise MemoryError(f"Expected an object at row {index}")
    body = row.get("text")
    if not isinstance(body,str) or not body.strip():
        raise MemoryError(f"Missing evidence text at row {index}")
    origin = row.get("source_ref") or f"local:imports/{filename}#{index}"
    timestamp = row.get("occurred_at") or occurred_at
    identity = row.get("source_id") or sha256(canonical([filename,index,body,origin]).encode()).hexdigest()
    return {"source_id":str(identity),"source_ref":str(origin),"text":body,"occurred_at":timestamp}


def text_rows(content, name):
    return [{"text":content.decode("utf-8-sig")}]


def json_rows(content, name):
    data = json.loads(content.decode("utf-8-sig"))
    return data if isinstance(data,list) else [data]


def csv_rows(content, name):
    return list(csv.DictReader(StringIO(content.decode("utf-8-sig"), newline="")))


def stateboard_rows(content, name):
    if name.casefold().endswith(".csv"):
        sheets = [("CSV",csv_rows(content,name))]
    else:
        from openpyxl import load_workbook
        try:
            book = load_workbook(BytesIO(content),read_only=True,data_only=True,keep_links=False)
        except (OSError, KeyError, ValueError) as exc:
            raise MemoryError("The workbook copy could not be opened") from exc
        try:
            sheets = []
            for sheet in book.worksheets:
                if sheet.title.casefold().strip() not in ("stateboard","activity log","activity_log"):
                    continue
                rows = iter(sheet.values)
                headers = next(rows, ())
                sheets.append((sheet.title,[dict(zip(headers,row)) for row in rows if any(v is not None for v in row)]))
        finally:
            book.close()
        if not sheets:
            raise MemoryError("Expected a Stateboard or Activity Log worksheet")
    result = []
    for name_, rows in sheets:
        for index, row in enumerate(rows, 2):
            fields = {str(k).strip():v for k,v in row.items() if k and v is not None and str(v).strip()}
            if fields:
                result.append({"text": " | ".join(f"{k}: {v}" for k,v in fields.items()),
                               "source_ref":f"local:stateboard-copy/{name}#{name_}!{index}"})
    return result


def registry():
    connectors = Connectors()
    for item in (
        Connector("text","Local text or Markdown",(".txt",".md"),text_rows),
        Connector("json","Structured JSON",(".json",),json_rows),
        Connector("csv","Structured CSV",(".csv",),csv_rows),
        Connector("stateboard","Stateboard workbook copy",(".xlsx",".csv"),stateboard_rows),
    ):
        connectors.register(item)
    return connectors
