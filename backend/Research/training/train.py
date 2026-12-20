"""Plan supervised fine-tuning, GRPO, or both in sequence."""

from ._plan import plan_parser, print_plan

METHODS = {
    "sft": ("sft",),
    "grpo": ("grpo",),
    "sft-grpo": ("sft", "grpo"),
}


def main():
    parser = plan_parser("Plan agent training")
    parser.add_argument("--method", choices=METHODS, help="Omit to leave the strategy undecided")
    parser.add_argument("--sft-data", help="Planned supervised training dataset path")
    parser.add_argument("--grpo-data", help="Planned rollout training dataset path")
    args = parser.parse_args()
    data_paths = {"sft": args.sft_data, "grpo": args.grpo_data}
    methods = METHODS.get(args.method, ())
    if any(path and key not in methods for key, path in data_paths.items()):
        parser.error("Choose a --method that uses every supplied training path.")
    stages = [
        {"stage": method, "data_path": data_paths[method]}
        for method in methods
    ]
    print_plan(args, "train", stages)


if __name__ == "__main__":
    main()
