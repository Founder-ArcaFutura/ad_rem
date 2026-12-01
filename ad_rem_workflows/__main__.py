"""Run the bundled headless workflows against the local replay fixture."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from ad_rem import Store, replay
from .builtins import make_registry
from .research_extension import install
from .service import WorkflowService


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("demo", "catalog"))
    parser.add_argument("--db", default=":memory:", help="Workflow history database")
    args = parser.parse_args()
    registry = make_registry()
    install(registry)
    if args.command == "catalog":
        print(json.dumps(registry.catalog(), indent=2))
        return
    fixture_dir = Path(__file__).resolve().parent.parent / "templates"
    with closing(sqlite3.connect(args.db)) as db, closing(sqlite3.connect(":memory:")) as memory:
        service = WorkflowService(db, registry)
        store = Store(memory)
        replay(store)
        results = {}
        for workflow in ("project_briefing", "research_context"):
            definition = json.loads((fixture_dir / f"{workflow}.json").read_text(encoding="utf-8"))
            version = service.latest_version(workflow)
            if not version or service.graph(workflow, version) != definition:
                proposal = service.propose(workflow, definition, base_version=version)
                version = service.approve(
                    workflow, definition, base_version=version, digest=proposal["digest"],
                    operator="local-fixture-demo", grants=("memory.read",),
                )
            run_id = service.execute(workflow, version, grants=("memory.read",), context=store)
            results[workflow] = {"id": run_id, **service.get_run(run_id)}
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
