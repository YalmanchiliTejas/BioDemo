"""Run supervised fine-tuning, GRPO, or both in sequence."""

from ._plan import plan_parser, dispatch

METHODS = {
    "sft": ("sft",),
    "cold-start": ("cold-start",),
    "bridge": ("bridge",),
    "cold-bridge": ("cold-start", "bridge"),
    "curriculum": ("cold-start", "bridge", "grpo"),
    "grpo": ("grpo",),
    "sft-grpo": ("sft", "grpo"),
}


def main():
    parser = plan_parser("Train a machine-design agent")
    parser.add_argument("--resume-from", help="Trusted debugging/latest.pt from a matching training run")
    parser.add_argument("--method", choices=METHODS, help="Omit to leave the strategy undecided")
    parser.add_argument("--sft-data", help="Machine demonstration JSONL path")
    parser.add_argument("--cold-cache", help="Private verified action replay from prepare_teachers")
    parser.add_argument("--cold-data", help="Reviewed, replayable whole teacher trajectories")
    parser.add_argument("--cold-epochs", type=int, choices=(1, 2), default=1)
    parser.add_argument("--bridge-data", help="Separate training tasks for rejection sampling")
    parser.add_argument("--bridge-rollouts", type=int, choices=range(8, 17), default=8)
    parser.add_argument("--bridge-min-reward", type=float, default=.5)
    parser.add_argument("--grpo-data", help="Machine practice JSONL path")
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--grpo-lr", type=float, default=5e-6)
    parser.add_argument("--epochs", type=int, default=1, help="GRPO or legacy SFT epochs. Cold-start uses --cold-epochs.")
    parser.add_argument("--rank", type=int, default=8)
    parser.add_argument("--group-size", type=int, default=4)
    parser.add_argument("--clip", type=float, default=.2)
    parser.add_argument("--beta", type=float, default=.04)
    parser.add_argument("--passes", type=int, default=2)
    parser.add_argument("--expected-steps", type=float, help="Rollout length target for diagnostics only")
    args = parser.parse_args()
    if args.expected_steps is not None and not 1 <= args.expected_steps <= args.max_steps:
        parser.error("Expected steps must be within the rollout budget.")
    if not 0 < args.bridge_min_reward <= 1:
        parser.error("Use a bridge reward threshold in (0, 1].")
    if args.method == "bridge" and not args.checkpoint:
        parser.error("Supply --checkpoint from cold-start SFT for the bridge.")
    if args.method in ("cold-start", "cold-bridge", "curriculum") and args.checkpoint:
        parser.error("Start cold-start SFT from the base model.")
    data_paths = {"sft": args.sft_data, "grpo": args.grpo_data,
                  "cold-start": args.cold_data, "bridge": args.bridge_data}
    methods = METHODS.get(args.method, ())
    if any(path and key not in methods for key, path in data_paths.items()):
        parser.error("Choose a --method that uses every supplied training path.")
    stages = [
        {"stage": method, "data_path": data_paths[method]}
        for method in methods
        if not (args.method == "curriculum" and method == "bridge" and args.bridge_data is None)
    ]
    dispatch(parser, args, "train", stages)


if __name__ == "__main__":
    main()
