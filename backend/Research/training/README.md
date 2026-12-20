# Train and evaluate the machine-design agent

See [checkpoint audits and promotion checks](AUDITS.md) for the Inkling training workflow.

Use Python 3.11+ from the repository root. Start with a **local Hugging Face causal language model** in safetensors format, a compatible tokenizer with EOS, and one device that fits the model. The sampler uses the raw ReAct completion prompt. It does not download weights or execute model-supplied Python. Custom Inkling architecture support, distributed execution and Scholar resource sizing have not been verified.

```sh
python -m pip install -e './calibration[test]' -r backend/Research/training/requirements.txt
python -m pytest -q backend/Research/training/tests
```

Without `--output` each command prints a plan and exits. Supplying a **new** output directory executes it. Keep datasets, checkpoints and logs in a private scratch directory outside Git. The examples use environment variables pointing to local directories.

## Run on Scholar

Submit from the BioDemo checkout root. All three scripts load Anaconda and activate the existing lowercase `rl` environment. They prepend the local calibration source and a scratch directory of pinned packages to `PYTHONPATH` for the job. The scripts use one GPU, six CPU cores, 64 GB RAM and a four-hour wall limit. They load weights offline. Keep your base model and data in absolute paths.

The scratch packages for the inspected Python 3.11 environment were installed once with the following command. Only repeat this in a fresh directory if rebuilding that environment. Set `RL_PACKAGES` to override the default path.

```sh
module load anaconda
conda activate rl
export RL_PACKAGES="$SCRATCH/sievance/training/rl-py311-v1"
python -m pip install --no-deps --target "$RL_PACKAGES" transformers==4.57.6 peft==0.22.0 huggingface-hub==0.36.2 sympy==1.14.0 mpmath==1.3.0
PYTHONPATH="$RL_PACKAGES" python -m pip check
```

Point `DATA` at a complete release using the file names in the curriculum and evaluation commands below. Run each command only after the preceding stage has a suitable checkpoint. The default `METHOD=curriculum` runs the three training stages in order. Use separate jobs with `METHOD=cold-start`, `METHOD=bridge` and `METHOD=grpo` if needed. Bridge and GRPO jobs need `ADAPTER` from the previous stage. A rejected bridge leaves the cold-start adapter in use. Each job uses a new output directory under `$SCRATCH/sievance/training/runs/<job-id>/<operation>` unless you set `RUN` to override its parent directory.

```sh
export BASE="$SCRATCH/models/my-local-model"
export DATA="$SCRATCH/sievance/training/release-v1"
scripts=backend/Research/training
bash "$scripts/train.sh" --dry-run
sbatch "$scripts/train.sh"

# After training, replace the job ID and select a checkpoint listed in result.json.
export ADAPTER="$SCRATCH/sievance/training/runs/12345/train/grpo-1"
sbatch "$scripts/validate.sh"
# Only after selection is frozen
sbatch "$scripts/test.sh"
```

A dry run prints arguments only. Before scheduling a large release, measure time and memory with the target model. Epoch checkpoints contain adapters and receipts. A job interrupted mid-epoch cannot resume from that step. Timing estimates cover the current phase only. Cold-start replay counts episodes, supervised updates count actions, bridge sampling and GRPO count tasks. For example, 300 episodes with 15 actions each give 4,500 updates per epoch. Budget separately for 8–16 bridge rollouts per task, the accepted actions, and GRPO sampling, grading and optimizer passes.

### Monitor the run

Each operation writes `debugging/metrics.jsonl`, TensorBoard events under `debugging/tensorboard/` and summary snapshots beside them. The JSONL contains numeric diagnostics. Keep the separate task traces, prompts, scores and private files restricted. To view events, open one SSH session with forwarding, activate `rl` there, then start TensorBoard in that session on the same host. Open http://127.0.0.1:6006 locally.

```sh
ssh -L 6006:127.0.0.1:6006 tyalaman@gpu.scholar.rcac.purdue.edu
module load anaconda
conda activate rl
tensorboard --host 127.0.0.1 --port 6006 --logdir "$SCRATCH/sievance/training/runs"
```

* Compare group mean reward, cumulative mean, spread, pass fraction, reference floor, masked faults, failed physics and all-zero or tied groups. Each attempted rollout counts. A disagreement between gates, reward and normalized advantages aborts the update. These checks cannot detect omitted physics or an incorrect rubric.
* Compare loss, KL, clip fraction, gradient norm and learning rate per optimizer update. Step spread is population standard deviation. Step deviation compares with the cold-start mean length including halts, or a configured `EXPECTED_STEPS` in the range 1 through `MAX_STEPS`. Standalone stages need that setting for target deviations. It has no reward effect.
* Tokens per second covers generation. Rollouts per second includes tool calls and grading. Inspect truncation rates, budget hits and the timing panels for remaining seconds per phase. Compare frozen validation and test metrics independently.

### Figure 4 teacher pilots

```sh
python -m backend.Research.training.teacher_pilot "$SCRATCH/teacher-pilot"
python -m backend.Research.training.tablet_pilot "$TABLET_SQLITE" "$SCRATCH/tablet-pilot"
```

Use new directories. The synthetic report traces the goal, signals, knowledge, formulation, missing terms, learner choice, fit, validation and submission. The last step submits a checked design without deploying it. The chamber tests a direct correction. The meter compares several indirect learners. The third example stops on missing coverage. Keep the overlapping meter histories together. The tablet pilot reads a staged SQLite database in read-only mode. Its real records illustrate two preflight halts. Both folders have action-level `actions.jsonl` and `partitions.json` for the SFT loader. Only the synthetic folder includes replayable private `private/teachers.jsonl` and relative development files. These small scripted samples still require review and cannot fill the production cold-start release by themselves.

## Input contract for dataset authors

Use one shared `partitions.json` such as `{"train":["A","B"],"validation":["C"],"test":["D"]}`. Keep all revisions and aliases of each physical asset together. Record the same canonical IDs in every release. The worker rejects cross-partition tasks, reused task manifests between stages and a changed inventory at checkpoint reload. Different manifest IDs alone cannot establish independence. Remove overlapping source records before publishing.

Stage files contain one JSON object per line, optionally gzip compressed. Paths resolve relative to the stage file. Use the [machine harness](../digital_twin_agent/MACHINE.md) and [GRPO practice rubric](../rl_environment/MACHINE_GRPO.md) formats.

| Stage | Required fields in each row |
|---|---|
| SFT | `equipment_id`, `manifest_id`, `source`, `prompt`, `completion`. The completion is a string containing one reviewed JSON action. Use the [teacher recorder](machine_demo.py) for an example. Keep whole episodes together. |
| GRPO | `manifest_id`, `clean_file`, `rubric`. Include the shared inventory as `rubric.partitions` and the [private answer key](../digital_twin_agent/STRUCTURE.md) as `rubric.structure`. Use [fixture](../rl_environment/grpo_demo.py) for a synthetic example. The evaluator reserves practice runs before sampling. |
| Validation and test | `goal`, `manifest_id`, `clean_file`, `final_file`, `structure`. The last field is the private answer key. Each evaluation asset has its own development and sealed files. Validation uses the validation assets only. The final test uses separate test assets after checkpoint selection. |

The historical motor-discovery pilot has a different action format. Generate the machine tasks independently. Keep evaluator files accessible only to the trusted worker. Record dataset versions externally. The worker hashes input files, base model files and adapter files for reproducibility. It cannot authenticate the publisher.

## Cold start, rejection sampling and GRPO

Use the curriculum command to rehearse the three stages. Omit `--output` for a plan without any model updates.

```sh
python -m backend.Research.training.train --method curriculum \
  --model "$BASE" --partitions "$DATA/partitions.json" \
  --cold-data "$DATA/teachers.jsonl.gz" --cold-epochs 1 --rank 8 \
  --bridge-data "$DATA/bridge.jsonl.gz" --bridge-rollouts 8 --bridge-min-reward 0.5 \
  --grpo-data "$DATA/grpo.jsonl.gz" --group-size 4 --clip 0.2 --epochs 1 \
  --output "$RUN/curriculum"
```

Keep all three sets of manifests disjoint. The required files are training tasks. The raw equipment archives on scratch still need an equipment inventory, development manifests, private grading rubrics and reviewed teacher decisions. Never feed evaluator records to the language model.

1. **Cold start** accepts 300–1,000 complete episodes, one per distinct training manifest. Each line contains the same fields as a GRPO practice row plus `source` and `actions` (a list of JSON tool objects). Supply no prompts, precomputed grades or observations. Replay recreates the public prompts. Each successful submission must clear the private gates and beat the deterministic reference. Include at least one successful trajectory that uses `{"tool":"lobo_summary"}` after proposing equations. This tool refits the draft physics on all other training batches for each omitted batch and reports the mean and worst per-output errors. It does not score the final hybrid.
2. **Reviewed halts** belong in the same cold-start file. Use a trusted reviewer to set `reviewed_halt` to the exact nonempty reason in the last action, for example `{"tool":"halt_with_reason","reason":"The meter identification is unresolved."}`. Include at least one such trajectory. Load the split and inspect evidence before halting. The reviewer determines whether abstention is warranted. Automated checks enforce legal replay and consistency with the review. A halt earns zero in RL. Ordinary scripted teacher actions or reviewed external traces use the same replay path. Cold-start LoRA uses one or two epochs, with completion, newline and EOS targets.
3. **Rejection sampling** uses the GRPO task format on separate training manifests. Generate 8–16 stochastic episodes per task from a single frozen cold-start adapter. Reject tool errors, incomplete stops and all failed gates. Keep at most one highest-scoring episode per task above the reference margin and at or above the configured reward threshold. The 0.5 default is a pilot choice on the normalized reward scale. This test is independent of the within-group variance used in GRPO. All rollouts finish before the single supervised bridge epoch. If no trace qualifies, skip the update and retain the cold-start checkpoint. The first-sample pass rate is a training diagnostic. Measure generalization separately on unseen validation assets.
4. **GRPO** starts from the latest accepted adapter. Each candidate must pass the gates and strictly exceed the task reference plus margin before group normalization. All-failed and tied groups produce no update. The clip parameter limits the policy probability ratio in the objective. It does not determine whether a candidate is eligible.

Use `--method cold-bridge` for only the first two stages, `--method cold-start` for the first, or `--method bridge --checkpoint ...` to resume from a cold-start receipt. Omit `--bridge-data` in curriculum mode to go directly to GRPO. Existing `sft` and `sft-grpo` methods continue to consume action rows. Keep generated action files separate from the private `bridge-grades.jsonl` and trusted run receipts.

## Recover interrupted training

`train.sh` runs each attempt in a fresh `$RUN/attempts/000001` style directory. The `$RUN/train` symlink follows the current attempt. Keep earlier attempts for provenance, adapter receipts and bridge samples. Each attempt has its own `debugging/metrics.jsonl` and TensorBoard events. Use `tensorboard --logdir "$RUN/attempts"` to see all segments. The step numbers continue from the last save.

The job restarts an exited trainer until it sees an atomically published `result.json`. Three consecutive attempts without a new checkpoint end the loop with an error. Intentional cancellation stops the job. Four minutes before the wall limit, the batch shell asks the trainer to save at the next action or group boundary. It waits up to two minutes and requests `scontrol requeue` with the same job ID. Queue delays, scheduler limits and emergency kills can still interrupt a run.

For a separate submission after a timeout, set `RESUME_FROM` to an absolute path to a trusted `debugging/latest.pt` and choose a fresh run root. Keep the original run directory and settings, including dataset and base paths. The CLI equivalent is `--resume-from FILE --output NEW_DIRECTORY`. Use `--checkpoint` separately for the initial adapter of a new stage.

SFT saves after the first update, every 20 actions and at epoch end. GRPO saves after each complete group and preserves its frozen reference. Rejection sampling saves after each task. Checkpoints include adapter and optimizer state, stage, epoch, cursor, PyTorch random states and metric counters. Incomplete work after the last save repeats. Old single-epoch cold-start files lack random states and parameter names. Only use those with the original dropout-free policy and parameter order.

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
