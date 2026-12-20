import argparse
import json

from ..digital_twin_agent.inkling import DEFAULT_MODEL


def plan_parser(description):
    parser = argparse.ArgumentParser(description=f"{description} (plan only)", allow_abbrev=False)
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model or checkpoint ID")
    parser.add_argument("--revision", help="Model revision")
    return parser


def print_plan(args, operation, stages):
    print(json.dumps({
        "status": "plan_only",
        "operation": operation,
        "model_id": args.model,
        "revision": args.revision,
        "stages": stages,
    }, indent=2))


def evaluation_plan(operation, split):
    parser = plan_parser(f"Plan {split} evaluation")
    parser.add_argument(f"--{split}-data", dest="data_path", help="Planned dataset path")
    args = parser.parse_args()
    print_plan(args, operation, [{"stage": split, "data_path": args.data_path}])
