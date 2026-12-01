"""Stage, form, review, persist and recall information from a local workspace."""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from ad_rem_workflows.builtins import make_registry
from ad_rem_workflows.core import run
from .application import OPERATOR_GRANTS, local_memory
from .modules import install
from .ontology import MemoryError


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def template(name):
    return read(Path(__file__).resolve().parent.parent / "templates" / f"{name}.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="ad-rem-memory.sqlite")
    parser.add_argument("--workspace", default="local")
    parser.add_argument("--retention-days", type=int)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stage").add_argument("evidence")
    form = commands.add_parser("form")
    form.add_argument("source_id")
    form.add_argument("--kind", default="claim")
    form.add_argument("--owner", default="")
    approval = commands.add_parser("approve")
    approval.add_argument("packet")
    approval.add_argument("--reviewed", action="store_true", required=True)
    commands.add_parser("persist").add_argument("approval")
    recall = commands.add_parser("recall")
    recall.add_argument("task", choices=("briefing", "research"))
    recall.add_argument("--query")
    args = parser.parse_args()

    try:
        with local_memory(args.db, args.workspace, grants=OPERATOR_GRANTS,
                          retention_days=args.retention_days) as context:
            memory = context.memory
            if args.command == "stage":
                evidence = read(args.evidence)
                memory.repository.stage(memory.authority, evidence)
                result = {"staged": evidence["source_id"]}
            elif args.command == "approve":
                body = read(args.packet)
                approved = body.get("outputs", body).get("packet", body)
                result = {"approval": memory.repository.review(memory.authority, approved)}
            else:
                registry = make_registry()
                install(registry)
                if args.command == "form":
                    graph = deepcopy(template("memory_formation"))
                    graph["nodes"]["capture"]["config"]["source_id"] = args.source_id
                    graph["nodes"]["classify"]["config"].update(kind=args.kind, owner=args.owner)
                elif args.command == "persist":
                    graph = template("memory_persist")
                    graph["nodes"]["persist"]["config"]["approval"] = args.approval
                else:
                    graph = template(f"memory_{args.task}")
                    if args.query is not None:
                        graph["nodes"]["intent"]["config"]["query"] = args.query
                allowed = ("memory.persist",) if args.command == "persist" else ()
                result = run(registry, graph, grants=OPERATOR_GRANTS, context=context, allowed_effects=allowed)
        print(json.dumps(result, indent=2))
        if result.get("status") == "failed":
            raise SystemExit(1)
    except (MemoryError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
