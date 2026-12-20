# Train and evaluate the machine-design agent

Use Python 3.11+ from the repository root. Start with a **local Hugging Face causal language model** in safetensors format, a compatible tokenizer with EOS, and one device that fits the model. The sampler uses the raw ReAct completion prompt. It does not download weights or execute model-supplied Python. Custom Inkling architecture support, distributed execution and Scholar resource sizing have not been verified.

```sh
python -m pip install -e './calibration[test]' -r backend/Research/training/requirements.txt
python -m pytest -q backend/Research/training/tests
```

Without `--output` each command prints a plan and exits. Supplying a **new** output directory executes it. Keep datasets, checkpoints and logs in a private scratch directory outside Git. The examples use environment variables pointing to local directories.

## Input contract for dataset authors

Use one shared `partitions.json` such as `{"train":["A","B"],"validation":["C"],"test":["D"]}`. Keep all revisions and aliases of each physical asset together. Record the same canonical IDs in every release. The worker rejects cross-partition tasks, reused task manifests between stages and a changed inventory at checkpoint reload. Different manifest IDs alone cannot establish independence. Remove overlapping source records before publishing.

Stage files contain one JSON object per line, optionally gzip compressed. Paths resolve relative to the stage file. Use the [machine harness](../digital_twin_agent/MACHINE.md) and [GRPO practice rubric](../rl_environment/MACHINE_GRPO.md) formats.

| Stage | Required fields in each row |
|---|---|
| SFT | `equipment_id`, `manifest_id`, `source`, `prompt`, `completion`. The completion is a string containing one reviewed JSON action. Use the [teacher recorder](machine_demo.py) for an example. Keep whole episodes together. |
| GRPO | `manifest_id`, `clean_file`, `rubric`. Include the shared inventory as `rubric.partitions` and the [private answer key](../digital_twin_agent/STRUCTURE.md) as `rubric.structure`. Use [fixture](../rl_environment/grpo_demo.py) for a synthetic example. The evaluator reserves practice runs before sampling. |
| Validation and test | `goal`, `manifest_id`, `clean_file`, `final_file`, `structure`. The last field is the private answer key. Each evaluation asset has its own development and sealed files. Validation uses the validation assets only. The final test uses separate test assets after checkpoint selection. |

The historical motor-discovery pilot has a different action format. Generate the machine tasks independently. Keep evaluator files accessible only to the trusted worker. Record dataset versions externally. The worker hashes input files, base model files and adapter files for reproducibility. It cannot authenticate the publisher.

## Run the stages

```sh
module=backend.Research.training
python -m "$module.train" --method sft-grpo --model "$BASE" \
  --partitions "$DATA/partitions.json" --sft-data "$DATA/sft.jsonl.gz" \
  --grpo-data "$DATA/grpo.jsonl.gz" --group-size 4 --output "$RUN/train"

python -m "$module.validate" --model "$BASE" --checkpoint "$ADAPTER" \
  --partitions "$DATA/partitions.json" --validation-data "$DATA/validation.jsonl" \
  --output "$RUN/validation"

python -m "$module.test" --model "$BASE" --checkpoint "$ADAPTER" \
  --partitions "$DATA/partitions.json" --test-data "$DATA/test.jsonl" \
  --output "$RUN/test"
```

Set `BASE` to the local model directory, `DATA` to the dataset directory and `RUN` to a fresh run root. For validation, set `ADAPTER` to a checkpoint listed in `train/result.json`, for example `$RUN/train/sft-1` or `$RUN/train/grpo-1`. Use a fresh validation directory for each checkpoint. Select on validation with failures included. Freeze that choice before running test. Protect the final test read permission separately.

Use `--method sft` or `--method grpo` with only that stage's file to run separately. Pass `--checkpoint` to initialize a new stage from an earlier adapter. The optimizer starts fresh. The adapter, base weights and partition inventory are checked on reload. Use `--epochs` for multiple passes over the same dataset in one run.

## Interpret a run

* SFT trains LoRA adapters on completion tokens plus newline and EOS. It preserves the whole prompt and refuses overlong examples. One action is one optimizer step.
* GRPO collects several complete ReAct trajectories per task and computes a clipped objective with a KL penalty against the frozen adapter at GRPO entry. The reference **policy** is separate from the deterministic **machine** used to establish the reward floor. Each trajectory contributes equally, with loss averaged over its generated tokens. All-failed and tied groups are logged and skipped. A stage without updates writes no checkpoint.
* Validation and test use greedy actions and audit frozen numerical twins on sealed normal runs. Check `evaluation.jsonl` for failures and review flags. The headline fraction includes every attempted task. It measures trajectory replay only. Separate fault detection needs a frozen detector.
* Defaults are pilot settings. Inspect `--help` for step, context and optimization limits. Check prompt lengths and memory on the chosen checkpoint before allocating a full run. This implementation runs serial rollouts and a single-device optimizer.

The CPU smoke tests use a tiny randomly initialized transformer. Scripted actions exercise a successful GRPO update and frozen test audit. Unscripted sampling exercises failure handling. These tests establish software behavior only.
