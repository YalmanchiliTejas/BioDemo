# GRPO practice scoring for the whole-machine harness

Use this local adapter to check which rollouts deserve a training update. It runs the existing [ReAct tools](../digital_twin_agent/react.py), fits candidates through the [machine harness](../digital_twin_agent/harness.py), and grades the frozen submissions after collecting all rollouts. The previous curriculum and motor benchmarks retain their own scores. Their ablation routines address different model objects, including fixed water-circuit variables. Here each ablation acts on an actual node in the proposed machine graph.

## Start locally

From the repository root with the [calibration dependencies](../digital_twin_agent/README.md#check-the-workflow-locally) installed, run the [scripted example](grpo_demo.py).

```sh
export PYTHONPATH=calibration/src
out=$(mktemp -d)
python -m backend.Research.rl_environment.grpo_demo "$out"
cat "$out/groups.jsonl"
python -m pytest -q backend/Research/rl_environment/tests/test_machine_grpo.py
```

The example compares the same synthetic meter and two histories. With idle readings the GP passes a private zero-command test. Without idle data its practice replay quality exceeds 0.9, yet the simulated meter reads about 2 W when commanded to zero. The allowed range is ±1 W. Its group is logged and dropped. The [chamber test](tests/test_machine_grpo.py) also checks both temperature trajectories, a heater-off constraint and removing the shared correction.

## Dataset handoff

The trusted training worker reads the following inputs. Keep raw data, grade logs, private rules and reference models outside the model server's mounts.

| Input | What to provide |
|---|---|
| Equipment partitions | One shared inventory of canonical equipment IDs for train, validation and test. Use the same inventory for SFT and GRPO. Resolve aliases and replacement assets upstream. The adapter rejects duplicate IDs across partitions and tasks outside train. Empty validation/test lists are useful for smoke tests only. |
| Offline data | The locked manifest ID plus [development/clean.json](../digital_twin_agent/data_preprocessing/README.md). No final file is needed. Reserve the last K whole validation runs for private practice. Leave at least three validation runs for model selection. Include representative modes in each cohort. |
| Goal | Equipment ID, revision, family, process and trusted channel inventory. Provide units and known bounds. Keep roles and output tolerances in the [private structure key](../digital_twin_agent/STRUCTURE.md) in `rubric.structure`. A wrong machine or subsystem classification gives zero reward. |
| Reference | A deterministic machine plan chosen before sampling. It fixes which first readings initialize states. It fits only on the public side of the split. Choose a credible baseline. A weak reference makes gains easy. |
| Rules | Independent physical limits covering each output. Specify linear sums of current channels in `terms`, backward differences per second in `rates`, inclusive `lower` and `upper` limits, and optional `set_controls` constants within documented bounds. The evaluator uses predicted outputs and recorded or intervened inputs. Review coefficient units and numerical tolerances with an engineer. |
| Task labels | Stable archetype for reporting, e.g. an operating regime or fault class. Set `require_hybrid` only when the task genuinely needs a correction. |
| Provenance | Retain the dataset snapshot, shared inventory, rubric, source revision, sampler settings and checkpoint revision alongside each run. The log includes a task digest, manifest ID, revision and scoring evidence. |

The example reserves a single practice batch as a smoke test. Use several diverse batches and rotate practice tasks during training. The cumulative information returned through reward can overfit a fixed practice cohort. Never generate SFT traces from the full development view of a task that later needs those withheld practice readings. Split before recording demonstrations. Keep final equipment and fault cases separate from all updates.

## Trainer interface

```python
from backend.Research.rl_environment.machine_grpo import MachineGrader

grader = MachineGrader(rubric, manifest_id=manifest_id, clean_file=clean_file)
with open("training-groups.jsonl", "a") as log:
    group = grader.run_group(samplers, revision=checkpoint_revision, log=log)
if group["keep"]:
    advantages = group["advantages"]  # incoming sampler order
```

Supply at least two trusted sampler functions for the same checkpoint and task. Each receives the current public prompt and returns one JSON action as text. Use separate sampling seeds. The trainer must retain token IDs, completion masks and old log probabilities for the corresponding trajectories. Keep those separate from evaluator logs. Drop the entire group before optimization when `keep` is false. A sampler exception aborts the incomplete group. A policy stop or exhausted action budget earns zero. Callback code runs in the trusted worker. Only prompt and completion text should cross the inference boundary. There is no OS sandbox inside this Python API.

## Reward and checks

1. For each output take the worst RMSE across private runs and their individual modes, divided by its fixed tolerance. The quality is `Q = 1 / (1 + max(normalized errors))`. This measures whole-trajectory replay. Claims about future horizons require a separate forecast benchmark.
2. Reject missing evidence, changed initialization masks, missing modes, invalid simulation, failed physical checks, any error above tolerance or an output regression over 0.005 normalized units against the reference. Preserve reference-visible fault threshold crossings on the optional development challenges. The log records missing challenges as a zero count. Threshold crossings alone cannot establish diagnostic accuracy.
3. For every selected correction, disable it with other coefficients frozen and refit the reduced graph on the public side. Require improvement greater than 0.005 normalized error on the same output against both comparisons. A failed refit cannot establish contribution. This checks the correction's value. It does not prove the physical model is unique or complete.
4. Give failures zero. Also give zero when `Q <= Qref + 0.01`. Otherwise use `(Q - Qref) / (1 - Qref)`. Reject impossible floors before sampling. These thresholds are configurable engineering defaults. Efficiency has no reward weight pending calibration. Record action counts and compare cost among passing trials.
5. Drop all-zero groups and groups with population standard deviation at most 1e-8. For retained groups normalize each return with `(r - mean) / (std + 1e-8)`. Use [summarize](grpo.py) on all records to monitor attempts, dropped groups and failure reasons per family, asset and archetype. Investigate systematic failures before collecting more SFT examples.

The [training commands](../training/README.md) connect checkpoint sampling, policy optimization and independent checkpoint evaluation. The local scripted demo updates no weights and requires no DagsHub or cluster connection.
