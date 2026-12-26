import argparse
import json
import math
from pathlib import Path

from ..digital_twin_agent.inkling import DEFAULT_MODEL


def plan_parser(description):
    parser = argparse.ArgumentParser(description=description, allow_abbrev=False)
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Local base model directory for execution")
    parser.add_argument("--revision", help="Provenance label for the local model snapshot")
    parser.add_argument("--output", help="Run into a fresh directory. Omit to preview only.")
    parser.add_argument("--partitions", help="Shared equipment inventory JSON")
    parser.add_argument("--checkpoint", help="Frozen local adapter directory")
    parser.add_argument("--device", choices=["cuda", "cpu", "mps"])
    parser.add_argument("--context", type=int, default=32768)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--max-steps", type=int, default=24)
    parser.add_argument("--seed", type=int, default=42)
    return parser


def print_plan(args, operation, stages):
    print(json.dumps({
        "status": "plan_only",
        "operation": operation,
        "model_id": args.model,
        "revision": args.revision,
        "stages": stages,
    }, indent=2))


def dispatch(parser, args, operation, stages):
    if not args.output:
        return print_plan(args, operation, stages)
    if not stages or any(not item["data_path"] for item in stages) or not args.partitions:
        parser.error("Supply the method, corresponding data files and --partitions.")
    if not Path(args.model).is_dir() or Path(args.output).exists():
        parser.error("Supply a local --model directory and a new --output directory.")
    if not 1 <= args.max_steps <= 32 or args.context < 2 or args.max_tokens < 1:
        parser.error("Invalid action or token budget.")
    if operation == "train":
        if (min(args.passes, args.epochs, args.rank) < 1 or args.group_size < 2
                or not 0 < args.clip < 1 or not 0 <= args.beta < math.inf
                or not all(0 < rate < math.inf for rate in (args.lr, args.grpo_lr))):
            parser.error("Invalid optimizer or rollout configuration.")
    elif not args.checkpoint:
        parser.error("Evaluation requires --checkpoint.")
    from .runtime import execute
    return execute(args, stages, training=operation == "train")


def evaluation_plan(operation, split):
    parser = plan_parser(f"Run {split} evaluation")
    parser.add_argument("--runner", choices=("workspace", "legacy"), default="legacy")
    parser.add_argument(f"--{split}-data", dest="data_path", help="Planned dataset path")
    args = parser.parse_args()
    dispatch(parser, args, operation, [{"stage": split, "data_path": args.data_path}])
