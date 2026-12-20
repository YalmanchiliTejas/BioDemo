"""Inspect equations, build a candidate, or audit a frozen candidate."""

import argparse
import json
from pathlib import Path

from . import inkling


def _build(args):
    from .harness import TASKS, build, get_training_validation_test_data, run_agent, run_agent_from_split

    task = json.loads(args.task.read_text())
    options = dict(planner={"model": args.model, "revision": args.revision, "depth": args.depth},
                   port=args.port, max_steps=args.max_steps)
    metadata = {"source": "supplied_plan"}
    if args.manifest_id:
        inputs = dict(manifest_id=args.manifest_id, clean_file=args.export)
        if not args.plan:
            return run_agent_from_split(task, **inputs, **options)
        data = get_training_validation_test_data(task, **inputs)
        export, task = data.export, data.task
        metadata["manifest_id"] = data.manifest_id
    else:
        export = json.loads(args.export.read_text())
        if "split_lock" in export:
            raise ValueError("Supply the trusted --manifest-id for a prepared split.")
        task = TASKS.validate_python(task)
        if not args.plan:
            return run_agent(export, task, **options)
    return build(export, task, json.loads(args.plan.read_text()), planner=metadata)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("inventory", help="List reference IDs and implemented outputs")
    textbook = commands.add_parser("textbook", help="Inspect the source rows supplied to the agent")
    textbook.add_argument("name")
    lookup = commands.add_parser("catalog")
    lookup.add_argument("name")
    construct = commands.add_parser("build")
    construct.add_argument("--task", type=Path, required=True)
    construct.add_argument("--export", type=Path, required=True, help="Development export or prepared clean.json")
    construct.add_argument("--manifest-id", help="Trusted offline split ID. Omit batch lists from --task.")
    source = construct.add_mutually_exclusive_group(required=True)
    source.add_argument("--plan", type=Path, help="Use a supplied JSON proposal offline")
    source.add_argument("--revision", help="Use a running local Inkling checkpoint at this commit")
    construct.add_argument("--model", default=inkling.DEFAULT_MODEL)
    construct.add_argument("--port", type=int, default=30000)
    construct.add_argument("--depth", type=int)
    construct.add_argument("--max-steps", type=int, help="Default 24 for machine design, 10 for single replay")
    evaluate = commands.add_parser("audit")
    evaluate.add_argument("--export", type=Path, required=True)
    evaluate.add_argument("--candidate", type=Path, required=True)
    evaluate.add_argument("--structure", type=Path, help="Private per-equipment structure key")
    evaluate.add_argument("--previous", type=Path, help="Prior candidate for a shadow comparison")
    for command in (construct, evaluate):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "textbook":
            from .registry import get_textbook_equations
            print(json.dumps(get_textbook_equations(args.name), indent=2, ensure_ascii=False))
            return
        if args.command == "inventory":
            from .equipment import inventory
            print(json.dumps(inventory(), indent=2))
            return
        if args.command == "catalog":
            from .registry import describe
            print(json.dumps(describe(args.name), indent=2))
            return
        if args.command == "build":
            result = _build(args).model_dump(mode="json")
        else:
            from .harness import Bundle, audit

            frozen = Bundle.model_validate_json(args.candidate.read_text())
            previous = Bundle.model_validate_json(args.previous.read_text()) if args.previous else None
            manifest = frozen.candidate.planner.get("manifest_id")
            if manifest:
                from .data_preprocessing.evaluation import verified_final
                export = verified_final(frozen, manifest, final_file=args.export)["sealed_eval"]
            else:
                export = json.loads(args.export.read_text())
            from .structure import StructureKey
            key = StructureKey.model_validate_json(args.structure.read_text()) if args.structure else None
            result = audit(frozen, export, previous=previous, structure=key)
            if manifest:
                result["manifest_id"] = manifest
        payload = json.dumps(result, indent=2, allow_nan=False)
        with args.output.open("x") as stream:
            stream.write(payload + "\n")
        print(f"{result['candidate_id']}  {result.get('status', 'frozen')}  {args.output}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
