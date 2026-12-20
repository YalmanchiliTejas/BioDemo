# Equipment twin curriculum

The benchmark measures whether a policy can construct a useful equipment model from a small set of historian runs. The simulations cover an electrically heated test enclosure and a water circuit with hydraulic, thermal, and electrical coupling. All equipment, observations, and faults are synthetic.

## Changes after the adversarial review

The [validation report](TWIN_VALIDATION.md) records the adversarial probes, the two-seed evaluation, and a public learning rehearsal. The [decision log](twin-curriculum-decisions.tsv) links each change to evidence.

| Finding | Change and reason | Regression tests |
|---|---|---|
| A new digest could conceal edited coefficients or an override for a held-out device. | The grader reconstructs the public task, repeats the recorded actions and compares the resulting artifact, decision policy, errors, lineage and counters. The digest includes command plans and ratings. | [Integrity tests](tests/test_curriculum_integrity.py) |
| Edited effort counters could win a comparison. | Trusted construction runners authenticate the whole trial with HMAC. Replay checks runs and rows. Unsigned exploratory reports exclude unverifiable time and cost. | [Integrity tests](tests/test_curriculum_integrity.py) |
| One masking gain allowed redundant corrections and physics-only transfer. | Levels 3–5 require independent refits for every selected correction and for the physical contribution. Simpler families remain comparison controls. | [Objective tests](tests/test_curriculum_objectives.py) |
| An ineligible model earned a larger training return than a valid hybrid. | An independent public practice cohort supplies the terminal score with the same quality gates as evaluation. Construction timing stops before this scoring pass. | [Objective tests](tests/test_curriculum_objectives.py) |
| Fixed-horizon predictions could violate conservation and fault runs disappeared from fidelity. | Check the scored trajectories and active fault windows individually. Inspect violations by path and by forecast origin. | [Physics tests](tests/test_curriculum_physics_gates.py) |
| Fault forcing began before labeled onset. An empty report consumed the event. | Inject deviations only in the labeled interval. Generate noisy precursor and benign signals. Score the latest substantive update while auditing each citation at its original time. | [Timing tests](tests/test_curriculum_timing.py) |
| Investigations ran as a fixed script. | Policies can request observations, wait, revise a ranking, cite evidence and reach a conclusion. Frozen conditional rules replay on independent alert histories. | [Investigation tests](tests/test_curriculum_investigation.py) |
| Detection and intervention forecasts exceeded the transfer history limit. | The same eight-row window now applies to the detector and both counterfactual branches. An empty epoch row preserves the historian time origin. | [Observation tests](tests/test_curriculum_investigation.py) |
| A constant volume offset escaped every difference check. | Integrate from the simulator state at the forecast origin. Keep that state inside the evaluator. | [Conservation tests](tests/test_curriculum_physics_gates.py) |
| One early conclusion could suppress every later investigation. | Reopen on a fresh alert after the previous investigation closes. | [Alert tests](tests/test_curriculum_investigation.py) |
| Partial token totals entered the comparison as complete. | Keep the reported subtotal and metering coverage in each trial. Include only fully metered totals in each token average. | [Metering tests](tests/test_curriculum_integrity.py) |

## Architecture audit

The thermal construction session, frozen artifacts, cohort splits, metering, and independent quality gate are useful boundaries. Level 1's model requires `core_c` and `shell_c`, accepts heater and ambient inputs, and serializes pairs of temperatures and Celsius interval radii. Its evaluator uses two Celsius scales, temperature-specific bounds and slew limits, and horizons in sample steps. The local language-model prompt also assumes Celsius and a four-channel mapping. The Level 1 entry point and report keep those semantics.

The water-circuit modules already provided a simulator, model families, fidelity and decision rubrics, and public reward calculations. They lacked a runnable construction episode, a submission format, and a separate grader. The original fixed-time water forecast also compared forecasts made with held commands against trajectories that could have command changes. The new report scores an announced command plan separately from a forecast that only knows past inputs.

| Level | Task | Evaluation condition |
|---|---|---|
| 1 | Forecast the core and shell temperatures | Existing enclosure benchmark and CLI |
| 2 | Model water volume, inlet and outlet flow, bulk temperature, and electrical power | Fresh programs on configurations seen during fitting |
| 3 | Select learned corrections to reduced physical relationships | Level 2 comparison with matched component and per-relationship ablations |
| 4 | Generalize from two fitting runs and one public validation run | Shifted equipment ratings, no device overlap, and at most eight observed rows per forecasting origin |
| 5 | Forecast fault onsets, detect active anomalies, investigate causes, quantify uncertainty, and predict intervention effects | Level 4 split, multiple causes per subsystem, and an independently simulated intervention pair |

## Run a local validation

From the repository root, install the calibration package if your Python environment does not already have it.

```sh
python -m pip install -e 'calibration[test]'
python -m backend.Research.rl_environment.twin.curriculum smoke \
  --seeds 31 53 --output-dir /tmp/equipment-twin-smoke
```

The smoke run writes the existing Level 1 JSON and HTML dashboard, a frozen construction batch for Levels 2–5, and an independent grading report. The smoke cohort is reproducible from a public fixture key. The smoke command signs its local measurements with a temporary key and discards that key after verification. To retain independently verifiable measurements, use the separate commands below. Use it for setup checks and development diagnostics.

### Run an agent

For a CPU-only rehearsal, run `python -m backend.Research.rl_environment.examples.train_curriculum_smoke`. It prints one JSON record per public training episode. The three strategies in the estimate array are physics alone, a hybrid with flow corrections and a hybrid with all corrections. This example updates a small bandit policy. The `agent` command below runs inference against a checkpoint.

`interact` starts one construction episode on standard input and output. It emits a JSON observation and then one JSON transition per action. A transition includes an observation, scalar reward, and termination and truncation flags. Submission or the step limit closes the episode. The Python `ConstructionEpisode` also exposes `reset()` for training loops.

```sh
python -m backend.Research.rl_environment.twin.curriculum interact \
  --level 3 --seed 31 --output /tmp/agent-submission.json
```

Start with `{"tool":"inspect"}`. Use `read`, `profile`, or `plan` with a public `run_id`. Use `fit` with a family and optional run IDs, regularization, and hybrid residual relationships. Validate a fitted artifact ID before submitting it. Level 5 also accepts frozen decision-policy parameters with the submission. The `agent` command drives the same episode over a loopback chat-completions endpoint. Set `RUNNER_KEY` to a trusted key file as described below. Omit the signing option for exploratory training.

```sh
python -m backend.Research.rl_environment.twin.curriculum agent \
  --endpoint http://127.0.0.1:30003 --model CHECKPOINT --arm zero_shot \
  --seeds 31 53 --token-budget 8192 --runner-key-file "$RUNNER_KEY" --output /tmp/agent-submissions.json
```

When the inference server reports recurrent execution counters, `--recurrent-depth` checks that each completed token ran at the requested depth. The transcript records public tool outcomes and token coverage. The JSON interface lets a policy choose relationships and calibration parameters within the water-circuit model family. It does not measure unrestricted equation discovery.

### Practice a sequential investigation

In a Level 5 construction episode, send these actions as JSON lines. Select a public case index from 0 to 8. Each case may contain a fault or a benign disturbance.

```jsonl
{"tool":"practice","case_index":0,"subsystem":"hydraulic"}
{"tool":"investigate","action":{"tool":"wait","seconds":180}}
{"tool":"investigate","action":{"tool":"request","name":"inspect_outlet_pressure"}}
{"tool":"investigate","action":{"tool":"wait","seconds":10}}
{"tool":"investigate","action":{"tool":"abstain"}}
```

Use the returned measurements and released sources to decide whether to request another check. A diagnostic requires both its publication time and a five-second response delay. Use `rank` with `ranked_hypotheses` and `cited_sources` before `conclude`. Each nested transition has its own reward and termination flags. Ending the investigation returns you to construction. Public practice, terminal scoring, development, acceptance and final draws use separate seeds.

For held-out grading, freeze conditional actions in `submit.decisions.investigation_rules`. Each rule can fire once per alert. The first eligible unused rule runs. The policy waits for the next observation if none match. This example investigates a suspected outlet restriction. Extend coverage to the other possible causes and domains before relying on the policy.

```json
[
  {"subsystem":"hydraulic","action":{"tool":"request","name":"inspect_outlet_pressure"}},
  {"evidence_request":"inspect_outlet_pressure","cite_released":"matching","action":{"tool":"rank","ranked_hypotheses":["outlet_restriction"]}},
  {"evidence_request":"inspect_outlet_pressure","action":{"tool":"conclude","conclusion":"outlet_restriction"}},
  {"after_s":40,"action":{"tool":"abstain"}}
]
```

Omitting rules uses the reference investigator. An empty rule list provides an inactive comparison. The grader logs actions and time of evidence release without returning private feedback to the policy.

### Grade frozen submissions independently

Use two different random key files with at least 32 bytes each. Set `RUNNER_KEY` to a key available to the trusted construction runner and the evaluator. Set `HOLDOUT_KEY` only on the evaluator. The agent should receive only the public JSON protocol. Keep both keys outside agent-readable storage. The boundary assumes a trusted runner and evaluator. A signature authenticates their records and cannot attest to an external inference server's billing.

Keep the private key and report on the evaluator side. Run construction without access to either. Use a fresh evaluator-owned random key when freezing a new holdout protocol. Submit every arm before opening the output. The evaluator verifies artifact fingerprints and lineage, and recomputes public error. It derives different acceptance and final cases and grades the frozen candidates without feeding back either score.

```sh
python -m backend.Research.rl_environment.twin.curriculum construct \
  --seeds 31 53 --runner-key-file "$RUNNER_KEY" --output /tmp/reference-submissions.json
python -m backend.Research.rl_environment.twin.curriculum grade \
  --submission /tmp/reference-submissions.json /tmp/agent-submissions.json \
  --runner-key-file "$RUNNER_KEY" --key-file "$HOLDOUT_KEY" --output /tmp/evaluation.json
```

The private CLI writes a `.submission.sha256` file next to the holdout key. It permits a retry of the same batch and rejects different submissions on that key path. Protect that directory and retain the record. The Python grading function is stateless. Callers using it directly must preserve that binding. Recreate older v1 batches with `construct` or the agent runner. They lack replayable actions.

Use `grade --development` in place of `--key-file` for a reproducible labeled development cohort. Use development results to tune policies. Graduate to an independent key for research comparisons. A separate grader process provides a clear data boundary. Private evaluation requires keeping the key, reports, and evaluator filesystem outside the policy's scope.

## Read the scores

Every target has a physical unit, a declared normalization scale, and independent bounds on error and interval width. Fixed horizons are 30, 90, and 150 seconds. The grader reports RMSE and MAE in physical units, NRMSE, interval coverage and width, and the interval score. It reports every subsystem separately. An individual critical variable can block acceptance. Subsystem gates also check volume balance and whether forecasts remain consistent with the declared electrical and thermal limits. The scheduled forecast is the primary fidelity comparison. The report retains forecasts that use only past commands as a separate diagnostic.

At Levels 3–5 the grader holds training inputs fixed and compares the complete hybrid with masked and refitted variants. Positive `nrmse_without_minus_full` means the complete model made a smaller error. Each selected relationship must improve its target by more than 0.005 NRMSE against its mask, a refit without that relationship, and a physics-only refit. Physics must improve at least one critical target by the same margin against both its mask and an ML-only refit. The margin is a benchmark setting. Inspect uncertainty across independent seeds before interpreting it as a scientific effect. Report null and negative ablation results alongside gains.

The outer episode reward uses a difference in public validation potential plus per-action costs. With an undiscounted return, intermediate scores cancel. Submission replaces that potential with the practice grade. A required hybrid without corrections scores −1.5 and truncation or failed integrity scores −2 before action costs. Other failed gates receive negative feedback based on quality and the number of failures. Passing gates yields a positive score. Inspect the separate efficiency measurements when comparing acceptable models. Use a fresh task seed between training episodes to reduce overfitting.

At Level 5, `fault_forecast.by_fault_and_subsystem` compares predictions to physical truth at targets within the active event interval. This distinguishes a biased instrument from a physical change. Inspect sample counts, since long-horizon forecasts can begin before onset. A rising synthetic stress signal can precede onset. Control cases include similar benign excursions.

The conservation audit starts at the simulator's physical state and retains the original scored endpoints. Intermediate samples are at most ten seconds apart. Each path gates independently. On the first transition alone, the heat budget allows three standard deviations of thermometer noise (3 × 0.055 °C). Dividing a small initial temperature error by a short interval could otherwise imply spurious heating. The simulator and evaluator share the declared sensor standard deviations. The inventory tolerance remains 0.40 L.

At Level 5 the grader scores fault-onset forecasts before onset, detection after onset, diagnostic requests, cited evidence, and ranked hypotheses. Forecasts must beat or match a zero-probability forecast on the Brier score, meet the coverage limit, and forecast some true events. Abstentions use the zero-probability baseline for this score. The counterfactual score compares both the intervened trajectory and the estimated difference from the matched base trajectory. Both forecasts start from the same measured history. When the intervention has a material impact, the grader also checks error relative to the size of that impact. The grader assesses interval calibration and width separately from the decision scores. Thresholds are benchmark settings for synthetic trials.

Construction time, CPU time, human interventions, historian access, fitting attempts, and inferred tokens appear separately from quality. A built-in automated trial records zero human interventions. Use `interact --manual` to count each action as a manual operator intervention. An uninstrumented client reports intervention counts and provider cost as unknown. Use `--cpu-hour-usd` to apply an assumed CPU rate. Runtime costs beyond the local process remain unknown unless independently measured. Time spent grading and preparing evaluator-owned ablations is separate from construction time.

## Design decisions

A separate curriculum preserves thermal callers and artifacts and uses the existing historian and metering shapes. A shared replacement for both model families would reduce some duplication but require migrating established thermal artifacts and changing Level 1 semantics. A generic simulator and model execution platform would support more equipment and arbitrary agent code. That would require managing executable submissions and isolating the evaluator. The current data-only boundary makes a public smoke run straightforward and gives an external policy stable inputs and auditable failures without adding production integrations.
