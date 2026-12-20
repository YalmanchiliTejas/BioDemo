"""Trusted JSON runner. No private outcome enters an interactive response or training export."""

import argparse
import json
import sys
from pathlib import Path

from ..twin.curriculum_provenance import attest
from .bench import Episode, require
from .episodes import rollout
from .grading import grade
from .splits import SPLITS, STRIDE, VERSION


def emit(value):
    print(json.dumps(value, allow_nan=False, separators=(",", ":")), flush=True)


def interact(index, **limits):
    env = Episode(index, **limits)
    emit(env.observe())
    while not env.done:
        raw = sys.stdin.readline(8193)
        if not raw:
            env.step({"tool": "stop"})
            break
        require(len(raw) <= 8192, "Action exceeds 8192 characters.")
        try:
            action = json.loads(raw)
        except (ValueError, RecursionError):
            action = {}
        emit(env.step(action))
    return env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    reference = commands.add_parser("reference")
    play = commands.add_parser("interact")
    grader = commands.add_parser("grade")
    catalog = commands.add_parser("catalog")
    catalog.add_argument("--family")
    for cmd in (reference, play, export):
        cmd.add_argument("--start", type=int, default=0)
        cmd.add_argument("--max-steps", type=int, default=18)
        cmd.add_argument("--max-fits", type=int, default=160)
    for cmd in (reference, export):
        cmd.add_argument("--count", type=int, default=16)
    for cmd in (reference, play):
        cmd.add_argument("--split", choices=SPLITS, default="train")
    for cmd in (reference, play, grader):
        cmd.add_argument("--runner-key", type=Path, required=cmd == grader)
    for cmd in (reference, play, export, grader):
        cmd.add_argument("--output", type=Path, required=cmd != play)
    grader.add_argument("--evaluator-key", type=Path, required=True)
    grader.add_argument("--submission", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "catalog":
            from ..equation_library import catalog as lookup

            emit(lookup(args.family))
            return
        if args.output:
            require(not args.output.exists(), "Use a new output path.")
        key = (
            args.runner_key.read_bytes() if getattr(args, "runner_key", None) else None
        )
        if args.command == "grade":
            batch = json.loads(args.submission.read_text())
            result = grade(batch, key, args.evaluator_key.resolve())
            with args.output.open("x") as f:
                json.dump(result, f, allow_nan=False)
            emit({"accepted": result["accepted"], "total": result["total"]})
            return
        split = getattr(args, "split", "train")
        count = getattr(args, "count", 1)
        require(
            0 <= args.start < args.start + count <= STRIDE, "Invalid episode range."
        )
        limits = {
            "split": split,
            "max_steps": args.max_steps,
            "max_fits": args.max_fits,
        }
        if args.command == "export":
            with args.output.open("x") as f:
                for index in range(args.start, args.start + count):
                    _, rows = rollout(index, **limits)
                    for row in rows:
                        f.write(
                            json.dumps(row, separators=(",", ":"), allow_nan=False)
                            + "\n"
                        )
            return
        if split != "train":
            require(
                key and len(key) >= 32 and args.output, "Sign evaluation submissions."
            )
        if args.command == "interact":
            records = [interact(args.start, **limits).record()]
        else:
            records = [
                rollout(index, **limits)[0].record()
                for index in range(args.start, args.start + count)
            ]
            for record in records:
                record["metrics"]["human_interventions"] = 0
            emit(
                {
                    "submitted": sum(bool(r["artifact"]) for r in records),
                    "total": len(records),
                }
            )
        if args.output:
            batch = {"version": VERSION, "records": records}
            with args.output.open("x") as f:
                json.dump(
                    attest(batch, key) if key is not None else batch, f, allow_nan=False
                )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
