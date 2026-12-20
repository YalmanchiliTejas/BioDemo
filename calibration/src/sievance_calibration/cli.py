"""CLI adapters that keep training, final validation, and frozen replay separate."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ValidationError

from .data import Cohort, ReplayInput
from .engine import FrozenModel, fit, replay, validate
from .onboarding import prepare
from .physics import DEFAULT_PHYSICS, PHYSICS_MODELS
from .study import learning_curve


def read(path: Path, model):
    return model.model_validate_json(path.read_bytes())


def write(path: Path, output: dict | BaseModel):
    payload = output.model_dump(mode="json") if isinstance(output, BaseModel) else output
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as sink:
        temp = Path(sink.name)
        try:
            json.dump(payload, sink, indent=2, allow_nan=False)
            sink.write("\n")
            sink.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def paths(parser: argparse.ArgumentParser, *names: str):
    for name in names:
        parser.add_argument(f"--{name}", type=Path, required=True)


def tuning(parser: argparse.ArgumentParser):
    parser.add_argument("--practical-gain-k", type=float, default=0.1)
    parser.add_argument("--gp-points", type=int, default=128)
    parser.add_argument("--seed", type=int, default=31)


def distinct(*items: Path):
    if len({item.resolve() for item in items}) != len(items):
        raise ValueError("Use distinct input and output paths.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fit and replay frozen equipment thermal models.")
    commands = parser.add_subparsers(dest="command", required=True)
    ingestion = commands.add_parser("prepare", help="Create a cohort from a simulation dataset export")
    paths(ingestion, "dataset", "output")
    for name in ("shelf-channel", "fluid-channel", "ambient-channel", "equipment-id"):
        ingestion.add_argument(f"--{name}", required=True)
    ingestion.add_argument("--run-kind", choices=("empty_chamber", "inert_load"), required=True)
    ingestion.add_argument("--batch", action="append", required=True)

    training = commands.add_parser("fit", help="Fit candidates and select on held-out batches")
    paths(training, "train", "selection", "model", "report")
    training.add_argument("--physics", choices=PHYSICS_MODELS, default=DEFAULT_PHYSICS)
    tuning(training)
    final = commands.add_parser("validate", help="Score the frozen candidates on unseen batches")
    paths(final, "model", "test", "report")
    prediction = commands.add_parser("replay", help="Predict a batch from its measured inputs and initial shelf temperature")
    paths(prediction, "model", "input", "output")
    study = commands.add_parser("study", help="Evaluate how error changes as whole training batches are added")
    paths(study, "train", "selection", "evaluation", "report")
    study.add_argument("--sizes", type=int, nargs="+", required=True)
    study.add_argument("--repeats", type=int, default=3)
    study.add_argument("--target-rmse-k", type=float)
    tuning(study)

    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            distinct(args.dataset, args.output)
            result = prepare(json.loads(args.dataset.read_bytes()), shelf_channel=args.shelf_channel,
                             fluid_channel=args.fluid_channel, ambient_channel=args.ambient_channel,
                             equipment_id=args.equipment_id, run_kind=args.run_kind, batch_ids=args.batch)
            write(args.output, result)
        elif args.command == "fit":
            distinct(args.train, args.selection, args.model, args.report)
            result = fit(read(args.train, Cohort), read(args.selection, Cohort), physics_id=args.physics,
                         practical_gain_k=args.practical_gain_k, gp_points=args.gp_points, seed=args.seed)
            write(args.model, result.artifact)
            write(args.report, result.report)
        elif args.command == "validate":
            distinct(args.model, args.test, args.report)
            write(args.report, validate(read(args.model, FrozenModel), read(args.test, Cohort)))
        elif args.command == "replay":
            distinct(args.model, args.input, args.output)
            write(args.output, replay(read(args.model, FrozenModel), read(args.input, ReplayInput)))
        elif args.command == "study":
            distinct(args.train, args.selection, args.evaluation, args.report)
            write(args.report, learning_curve(read(args.train, Cohort), read(args.selection, Cohort),
                                             read(args.evaluation, Cohort), sizes=args.sizes, repeats=args.repeats,
                                             seed=args.seed, target_rmse_k=args.target_rmse_k,
                                             practical_gain_k=args.practical_gain_k, gp_points=args.gp_points))
    except ValidationError as exc:
        for issue in exc.errors(include_input=False, include_url=False, include_context=False)[:5]:
            print(f"{'.'.join(str(part) for part in issue['loc'])}: {issue['msg']}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0
