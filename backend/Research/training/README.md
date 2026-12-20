# Plan agent training

To generate a reviewable synthetic machine design episode, follow [the machine walkthrough](../digital_twin_agent/MACHINE.md). The recorder writes prompt and completion rows plus a frozen numerical twin.

Use Python from the repository root. These commands print JSON with `status=plan_only`. They leave files and weights untouched. Run without a method to leave the strategy open.

```sh
python -m backend.Research.training.train
python -m backend.Research.training.train --method sft-grpo --sft-data demos.jsonl --grpo-data tasks.jsonl
python -m backend.Research.training.validate --validation-data validation.jsonl
python -m backend.Research.training.test --test-data held-out.jsonl
```

Choose `--method sft` or `--method grpo` for a single stage. The combined plan puts SFT first. Every command accepts `--model` and `--revision`. Null values identify inputs you have yet to choose.

Future [data scripts](../data) can supply demonstrations and rollout tasks. The [machine GRPO scorer](../rl_environment/MACHINE_GRPO.md) supplies gated returns and group advantages. Optimizer integration, weight updates and checkpoint scoring remain open. For an equipment model audit use the [digital twin agent](../digital_twin_agent) instead.
