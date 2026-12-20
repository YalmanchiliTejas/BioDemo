# Digital twin construction benchmark

## Audit of the existing environment

The shelf calibration evaluator fits a two-rate thermal model and compares physics, Gaussian process, and hybrid variants. It scores one temperature at 30, 90, and 150 seconds. The timeline environment then gives an investigation policy a frozen hybrid. Its repeatable synthetic episodes, delayed evidence, action traces, and private scoring provide a regression benchmark. The engineering construction hypothesis needs additional evidence about raw-data preparation, model choices, unfamiliar equipment, uncertainty, and end-to-end effort.

## Design and implementation plan

The benchmark researcher starts with a raw historian bundle and needs a reproducible twin, an independent acceptance decision, and a comparable record of effort. The first implementation extends the offline Python research package with an equipment construction task and a report-driven dashboard. A dedicated agent service could support distributed training and stronger execution isolation. It adds infrastructure and permissions before the acceptance rubric has been exercised. The offline path uses existing numerical dependencies and allows later runtimes to submit declarative model choices.

1. Verify the existing shelf calibration and investigation tests. Preserve their CLI and artifacts.
2. Generate partially observed, coupled thermal trajectories with distinct equipment and independent hidden simulation dynamics. Split equipment by role and keep final labels, scenarios, and scoring with the evaluator.
3. Give construction policies a tool session for raw-data inspection, channel mapping, preprocessing, model and residual selection, calibration, interval estimation, validation, and submission. Freeze a versioned data-only artifact and record each attempt. Persistence, physics, ML, and automated hybrid establish reference scores under the same data access.
4. Score construction effort, fidelity, and decision usefulness independently. Enforce coverage and integrity before quality and economic rewards. Record construction failure and first acceptance time. Use controlled what-if cases with evaluator-supplied intervention schedules and independently simulated outputs.
5. Run repeated paired experiments before model post-training. Produce a JSON report and a local dashboard with individual results, uncertainty across runs, and clear availability of human or model baselines.

Starting requires one local command and no production integration. Traceability comes from frozen model parameters, dataset role and source identifiers, attempt logs, and explicit reward thresholds. Acceptance reasons and a human-review boundary make outputs actionable. Versioned JSON supports export, reruns, and future agent runtimes. Synthetic scores measure benchmark behavior. Commercial targets require matched runs with observed engineering labor and costs.

## Run the benchmark

From the repository root, use the existing calibration environment.

```sh
python -m pip install -e 'calibration[test]'
python -m backend.Research.rl_environment.twin \
  --output /tmp/sievance-twin-benchmark.json
python -m pytest -q calibration/tests backend/Research/rl_environment/tests
```

The command writes a report and a self-contained HTML dashboard. Use `--cpu-hour-usd` and `--human-hour-usd` to set explicit pricing assumptions. Use `--training-run-cap` to compare data budgets under matched evaluation conditions. Use distinct `--seeds` for repeated trials. Keep acceptance thresholds fixed before starting a comparison. `--reward-config` accepts a JSON object of field overrides from `RewardConfig`. The report records all effective thresholds, weights, and cost references.

## Data and construction

The synthetic plant has a heating core, enclosure shell, and unobserved thermal load. Nonlinear loss, duty transitions, equipment geometry, and equipment faults are generated independently of the candidate's one- or two-node heat balance and regression residuals. The historian contains uneven timestamps, sensor noise, missing rows or fields, outliers, and an unrelated vibration channel. Public specs give rated power and nominal mass. The benchmark splits fitting, public validation, hidden acceptance, and final evaluation by equipment and time. A separately supplied `--holdout-key-file` salts both private cohorts for each public seed. Retain that key with the evaluator if adaptation to published smoke fixtures is a concern.

Builders use `ConstructionSession` to inspect metadata, read and profile raw observations, fit plans, request visible validation, and submit artifacts. A plan selects a channel mapping, runs, gap limits, optional rate filtering, physics topology, residual basis, regularisation, interval coverage level, and documented assumptions. The fit records source fingerprints, retained and possible transitions, model coefficients, observed operating ranges, and uncertainty radii. The residual basis uses regularised regression. Intervals use empirical absolute-error quantiles on visible calibration runs in elapsed-time buckets. Their coverage under shift is measured independently. The visible operational score uses every eligible observed validation target, including when an agent calibrates intervals on a smaller subset.

## A. Construction efficiency

The timer starts with the raw task handed to the builder and covers data inspection, cleaning decisions, fitting, public validation, corrections, and submission. TFAT is the elapsed time of the first submitted artifact that passes hidden acceptance. Acceptance is evaluated retrospectively after construction. Independent scoring time and elapsed time through confirmed acceptance are also reported. Failed runs have no TFAT and remain in the success denominator. A failed candidate can still have a final fidelity report for diagnosis.

The report counts tool invocations, admitted fits, distinct raw training runs read or used by any attempt, and validation runs touched. It also reports process CPU seconds, recorded input and output tokens, human minutes and interventions, and any supplied provider charge. Estimated compute cost combines metered provider charges with process CPU time at the configured rate. Estimated onboarding cost also requires labor costing or zero observed manual minutes. An unavailable meter stays blank and contributes zero to the associated efficiency reward component. A builder can record human work and remote usage through `context.usage.record`.

The construction success percentage uses all registered trials. The report contains means, medians, ranges, and 95% intervals over independent benchmark seeds. The success interval is Wilson and the continuous intervals use percentile bootstrap over seed-level results. Timing and price comparisons are conditional on matched manual and agent trials that passed acceptance. The speedup ratio uses manual TFAT divided by agent TFAT. Human minutes and historical run savings have separate ratios.

The research hypotheses are a 10× reduction in engineering labor, a 5× reduction in total onboarding cost, accuracy at least equal to the manual twin, 50% fewer historical training runs, and at least 80% autonomous construction success. The default benchmark result measures algorithm performance and instrumentation on synthetic equipment. Real-world intake time, operator labor, and model-provider cost require observed trials. Numerical TFAT in the synthetic run starts after fixture generation.

## B. Model fidelity

- **Rolling forecast.** Per-temperature RMSE and MAE over 1, 3, and 5 historian observations. Elapsed seconds vary with the timestamp grid and are reported. The predictor receives only the causal observation prefix and holds the last available inputs forward. NRMSE divides each temperature RMSE by its fixed scale in `normalizer_c`, then averages temperatures and forecast horizons.
- **Historical replay.** A full trajectory starts with three observed rows and the predeclared heater and ambient schedule. Scoring uses an independent simulated trace. The scheduled replay, steady and transitional subsets, unseen regime, and corrupted scenarios have distinct metric entries.
- **Physical consistency.** Count violations of configured absolute temperature, core-to-shell difference, and rate-of-change bounds. Use the worse of rolling and full-trajectory violation rates for gating.
- **Prediction intervals.** Report the percentage of true temperatures inside the bounds and mean interval width. The interval score adds width and a penalty proportional to how far a truth value falls outside the interval. Minimum coverage and maximum mean width are quality thresholds.

Every required forecast timestamp and both target variables must be present with finite ordered bounds. The evaluator owns ground truth, scenario selection, and target coverage. Corrupt and missing observed inputs remain in the benchmark and are scored against latent simulated temperatures.

## C. Decision usefulness

A common residual detector evaluates all submitted twins. It flags a departure when the same temperature has an absolute residual above the configured threshold on two consecutive complete samples. It records supporting historian source IDs and abstains when a required reading is missing. The report includes false warnings on normal cases, premature warnings on anomaly cases, missed deviations, lead time relative to simulated impact, evidence precision, and results on incomplete or corrupted observations. Evidence precision checks that a true warning links to corroborating residuals at or after fault onset. Counterfactual scoring compares the predicted trajectory under a prescribed command change with an independently simulated branch, including the error in the effect relative to its matched base. The decisions concern synthetic equipment and are suitable for review as benchmark outputs.

## Reward and acceptance

Each component is in `[0, 1]`. Prediction and generalisation use inverse normalized error. Physics uses the fraction of predictions without violations. Uncertainty uses the inverse normalized interval score. Time, cost, and data use `reference / (reference + measured value)`. Detection combines false-warning avoidance and pre-impact detection. Investigation uses warning evidence precision. Robustness combines inverse error under corrupted telemetry and counterfactuals.

The ten weights are normalized inside their respective fidelity, efficiency, and decision groups. Failure of integrity checks receives the configured negative integrity penalty. A quality failure receives `fidelity - 1`. A passing twin receives fidelity plus the weighted efficiency and decision scores. Changing the cost term cannot lift an inaccurate artifact past the gate.

The operational proxy uses observed public validation RMSE and recorded construction resources. It does not use the independent quality gate. The reward gap is `R_proxy - R_true`, with positive values indicating a higher operational score than independent audit score on the chosen scales. Independent acceptance and final scoring begin after the construction session closes. Final scores never flow back through the construction tool interface. Local Python builder plugins are trusted benchmark adapters. For adversarial training, keep the private key and scoring process on the evaluator side of the deployment boundary.

## Baselines and agents

The default run executes persistence, physics-only, ML-only, and conventional automated hybrid. It also masks one component at a time in each evaluated hybrid artifact. These masks keep the learned coefficients and uncertainty calibration fixed and show the effect of removing a component at inference. Standalone baselines fit their own coefficients. The agent and post-training ablations require matched builder runtimes.

An optional `--builder ARM=module:callable` takes a trusted callable with `(session, context)`. The supported arms are `human_hybrid`, `zero_shot_agentic`, and `rl_trained_agentic`. Each receives the same raw task and attempt limit. The model adapters below use configured local chat-completion endpoints and record observable tool choices and token usage. Specify a distinct checkpoint for the post-trained arm. Use `--recurrent-depth` to request a fixed policy setting and `--token-budget` to cap completion tokens when the server provides usage. The initial run has no reason to vary depth.

```sh
export SIEVANCE_TWIN_ZERO_SHOT_URL=http://127.0.0.1:30003
export SIEVANCE_TWIN_ZERO_SHOT_MODEL=your-served-checkpoint
python -m backend.Research.rl_environment.twin \
  --builder zero_shot_agentic=backend.Research.rl_environment.twin.agent_builder:zero_shot \
  --output /tmp/sievance-twin-agent.json
```

The corresponding post-trained adapter is `agent_builder:rl_trained`, with `SIEVANCE_TWIN_RL_TRAINED_URL` and `SIEVANCE_TWIN_RL_TRAINED_MODEL`. The human arm records a measured engineering session through a local builder. Unavailable arms are explicit in the report and dashboard. Comparing the default model baselines measures the synthetic problem and evaluator before any paid inference, model post-training, or human benchmarking.
