"""Run supervised fine-tuning, GRPO, or both in sequence."""

from ._plan import plan_parser, dispatch

METHODS = {
    "sft": ("sft",),
    "grpo": ("grpo",),
    "sft-grpo": ("sft", "grpo"),
}


def main():
    parser = plan_parser("Train a machine-design agent")
    parser.add_argument("--method", choices=METHODS, help="Omit to leave the strategy undecided")
    parser.add_argument("--sft-data", help="Machine demonstration JSONL path")
    parser.add_argument("--grpo-data", help="Machine practice JSONL path")
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--grpo-lr", type=float, default=5e-6)
    parser.add_argument("--epochs", type=int, default=1)
    parser.add_argument("--rank", type=int, default=8)
    parser.add_argument("--group-size", type=int, default=4)
    parser.add_argument("--clip", type=float, default=.2)
    parser.add_argument("--beta", type=float, default=.04)
    parser.add_argument("--passes", type=int, default=2)
    args = parser.parse_args()
    data_paths = {"sft": args.sft_data, "grpo": args.grpo_data}
    methods = METHODS.get(args.method, ())
    if any(path and key not in methods for key, path in data_paths.items()):
        parser.error("Choose a --method that uses every supplied training path.")
    stages = [
        {"stage": method, "data_path": data_paths[method]}
        for method in methods
    ]
    dispatch(parser, args, "train", stages)


if __name__ == "__main__":
    main()
