"""Read a source copy into the review inbox, or compact expired local memory."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .connectors import registry
from .runtime import intelligence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="ad-rem-studio.sqlite")
    parser.add_argument("--memory-db", default="ad-rem-memory.sqlite")
    parser.add_argument("--workspace", default="local")
    parser.add_argument("--retention-days", type=int)
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("import")
    ingest.add_argument("connector", choices=registry().entries)
    ingest.add_argument("file", type=Path)
    purge = commands.add_parser("purge-expired")
    purge.add_argument("--compact", action="store_true")
    args = parser.parse_args()
    with closing(sqlite3.connect(args.db)) as db, intelligence(
        db,args.memory_db,args.workspace,grants=("memory.stage","memory.purge"),retention_days=args.retention_days,
    ) as context:
        memory = context.memory
        if args.command == "import":
            timestamp = datetime.fromtimestamp(args.file.stat().st_mtime,timezone.utc).isoformat()
            rows = registry().parse(args.connector,args.file.name,args.file.read_bytes(),timestamp)
            result = memory.repository.import_batch(memory.authority,"imports",rows)
        else:
            result = memory.repository.purge_expired(memory.authority,compact=args.compact)
        print(json.dumps(result,indent=2))


if __name__ == "__main__":
    main()
