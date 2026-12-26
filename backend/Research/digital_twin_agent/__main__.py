"""Inspect equations, build a candidate, or audit a frozen candidate."""

import argparse
import json
import os
from pathlib import Path

from . import inkling


def _build(args):
    from .harness import TASKS, build, get_training_validation_test_data, run_agent, run_agent_from_split

    task = json.loads(args.task.read_text())
    if args.provider:
        if args.constrained or args.depth is not None or args.port is not None:
            raise ValueError("Port, depth and constrained decoding require local Inkling.")
        from .hosted import build_mistral
        return build_mistral(
            task, clean_file=args.export, manifest_id=args.manifest_id, runner=args.runner or "ssa",
            max_steps=args.max_steps, repair=not args.no_repair, model=args.model,
        )
    if args.runner == "ssa":
        raise ValueError("The SSA CLI requires --provider mistral.")
    options = dict(planner={"model": args.model, "revision": args.revision, "depth": args.depth},
                   port=30000 if args.port is None else args.port, max_steps=args.max_steps)
    if args.runner is not None:
        options["runner"] = args.runner
    if args.runner == "optimized":
        from .optimized import BASE_MODEL
        options["planner"].update(model=args.model or BASE_MODEL, depth=args.depth if args.depth is not None else 3)
        options.update(constrained=args.constrained, repair=not args.no_repair)
    elif args.constrained or args.no_repair:
        raise ValueError("Use --runner optimized for decoding options.")
    else:
        options["planner"]["model"] = args.model or inkling.DEFAULT_MODEL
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
    source.add_argument("--provider", choices=("mistral",),
                        help="Send the public engineering brief, signal summaries and tool observations to Mistral.")
    construct.add_argument("--model")
    construct.add_argument("--runner", choices=("legacy", "workspace", "optimized", "ssa"),
                           help="Defaults to ssa for Mistral and legacy for local Inkling.")
    construct.add_argument("--constrained", action="store_true", help="Request stage-specific JSON schema decoding.")
    construct.add_argument("--no-repair", action="store_true", help="Disable the single action repair on SSA or optimized ReAct.")
    construct.add_argument("--port", type=int)
    construct.add_argument("--depth", type=int)
    construct.add_argument("--max-steps", type=int, help="Default 24 for ReAct machine design, 10 for single replay, 6 for workspace or optimized")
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
            if args.provider and (args.output.exists() or not args.output.parent.is_dir()):
                raise ValueError("Choose a new output file in an existing directory before calling Mistral.")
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
        with open(args.output, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            stream.write(payload + "\n")
        print(f"{result['candidate_id']}  {result.get('status', 'frozen')}  {args.output}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
