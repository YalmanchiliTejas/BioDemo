# Phase 1 · model discovery

Use this package to train a construction specialist on the existing synthetic DC motor fixture. The policy receives a manual, drawing, nameplate and limited historical sensor data. It can propose and revise physical and learned relationships. The [earlier constructor](../constructor/README.md) remains a comparison control. The [original design review](../../reviews/hybrid_discovery/REVIEW.md) explains the shortcuts that motivated this work.

The [equation library](EQUATIONS.md) is independent of the motor. No additional equipment, production settings, vendor mappings or datasets were inferred. Before adding a device, obtain its technical specification and source records. The eight catalog families do not constitute eight simulated or validated machines.

## Quick start

The [saved motor dataset and replay instructions](../../datasets/README.md) cover supervised examples, online RL tasks, validation and reserved test identities.

See the [training readiness evaluation](SCORING_V2.md) for the latest shortcut, reward and signed replay checks.

Run from the repository root. Use an environment with the calibration test dependencies.

```sh
python -m pip install -e 'calibration[test]'
module=backend.Research.rl_environment.discovery
work=$(mktemp -d)
python -m "$module" catalog --family compaction
python -m "$module" export --count 16 --output "$work/train.jsonl"
python -m "$module" interact --start 7
```

The interactive runner first prints an observation. Send one JSON action per line. For example, start with `{"tool":"read","batch":"B0","start":53}`. The runner prints a transition with the updated stage, remaining actions, remaining coefficient solves, reward, evidence and completion flags. The [policy instructions](POLICY.txt) list all actions. The [reference policy](reference.py) is a scripted baseline that only receives the public JSON interface.

For a trusted rollout worker, construct `Episode(index, split="train", max_steps=18, max_fits=160)` from [bench.py](bench.py). Use `observe()`, `step(action)` and `reset()`. A reset reuses the same equipment. Use a new episode to change identities. The training export uses the actual recorded transitions and retains unsuccessful actions, rewards and truncations. Group the records by episode. Give the policy only current and past public observations and actions. Keep administrative group IDs, future actions, scores and grader outputs out of policy inputs. This runner supplies the environment and demonstrations. It does not optimize a language model.

## The construction loop

1. **Audit.** Map u to voltage, d to measured external torque and x to current, speed and angle. Outputs y observe those states, with sparse angle. Inspect the phase relay and command edge. Cite the public batch, transition tick and measured current in the audit. The runner verifies the observation against a page the policy accessed. A copied value demonstrates access only. The fixed policy comparison tests whether using residuals helps.
2. **Assemble.** Use the supplied electrical and rotational balances, shaft integration and a restoring term when the schematic supports it. Changing the audit or assembly clears the previous fitted candidate.
3. **Calibrate.** Select three to five distinct histories. Solve the midpoint balance regression for resistance and damping. Fixed coefficients are optional. Fit checks cover bounds, finite results, local rank and a scaled condition limit of 10,000. This does not prove global identifiability.
4. **Triage.** A clock mismatch routes to audit and a missing or extraneous spring routes to assembly. Calibration and each learned proposal use leave-one-batch-out predictions. Reports include per-output and phase errors, held and training batch IDs and residual associations. A sufficiently accurate physics fit can freeze with no corrections. Associations do not establish causation.
5. **Learn and revise.** Propose one to four dissipative corrections. Select electrical resistance or shaft damping, one to three inputs from i, w, u and d, and one to six knots. The basis options are piecewise linear ramps, Gaussian radial functions, sigmoid units and Bernstein polynomials. Each signal is normalized by one SI unit before computing a norm. Fit the coefficients jointly with the free linear parameters. The runner rejects ill-conditioned proposals and failed work balances. The policy can simplify, change inputs or change its batch selection.
6. **Estimate and freeze.** Optional EKF updates use only measured prefixes and skip missing angles. Open mode integrates from rest. Freeze closes the episode and returns an artifact digest plus a public practice report. The frozen JSON contains the audit, selected histories, training fingerprint, equations, fitted coefficients, estimator and version.
7. **Validate.** Independent validation measures new commands, a higher amplitude and disturbance frequency, and the effect of changing a command in a matched pair. The simulator uses finer Runge–Kutta integration. Candidates use implicit midpoint steps. Check the trajectory of each variable, the paired effect, work balance, and 0.5, 1 and 2 second forecasts. The forecast scales are 3 A, 3 rad/s and 6 rad. A worst normalized error above 0.12 blocks acceptance. Work error must remain below 1e-7 J.

Each learned term must improve its own measured output by more than 0.005 normalized RMSE against both its mask and the refit without that term. Resistance targets current. Damping targets speed. No output, including angle, may worsen beyond a numerical tolerance of 1e-12. The aggregate comparison with refitted physics requires the gain on every corrected balance. Refits use only public rows and re-estimate physical coefficients, including any fixed by the policy. The same contribution rule applies in cross-validation, practice and independent grading.

Version 2 reports prediction, contribution and mechanism recovery separately. Both independent draws must clear all three. For the synthetic motor the evaluator compares the set of corrected balances and input sets with the simulator after freeze. Different bases and knot choices can represent the same relationship. Missing or spurious relationships fail discovery even when forecasts are good. The test runner omits generator feedback. Its local practice score only measures predictive and ablation checks. The offline evaluator makes the final decision. Version 1 artifacts are incompatible with this scoring protocol.

## Rewards, resource budgets and evidence

Use the undiscounted sum of `reward`. The earlier potential uses weights 0.70 for prediction, 0.15 for time and 0.15 for data. Its differences cancel over an episode. The terminal practice grade, action costs and incremental [resource costs](../construction_cost.py) survive. `base_reward` is the comparison signal before resource charges. Do not add it again.

The cumulative resource charge is `0.15 × batches/(4 + batches) + 0.15 × fits/(32 + fits)`. Only its increment is charged per step. The reference of 32 solves is a design decision close to a typical one-term motor workload. A read counts a whole batch once. Repeated fitting still costs solves. The 32-solve reference is independent of the 160-solve default ceiling. Solve count is a deterministic compute proxy. Actual CPU seconds, elapsed seconds, rows, fits and actions are reported separately. Interactive human effort remains unknown unless observed by the external runner. Model inference cost and tokens require metering by the chosen training stack. Comparisons of compute across different environments must account for different work per optimizer call.

On train and public validation, only the terminal practice report can reveal whether the frozen structure matched. It supplies no target list. An incorrect structure gives a negative total return. Each distinct structure attempted after the first costs another 0.05, including valid proposals that fail fitting. This initial design weight equals ten successful action charges. Refining knots and changing basis alone incurs only normal action and resource costs. Recalibration does not reset the proposal history. The recorded `reward` already includes `search_cost`.

A successful action costs 0.005 and an invalid action costs 0.02. Abandonment or exhaustion of the action horizon receives −2 before costs. Failing to identify a model gives the policy a chance to change it within the remaining budget. Private results never enter rewards.

## Local checkpoint pilot

Use the exact served model ID and pinned revision of the intended checkpoint. The [pilot](pilot.py) performs inference on public validation. A local server must provide `/server_info` with the model and revision and `/v1/completions` with prompt and completion token counts. The optional `--depth` flag also requires the existing per-generation recurrent execution counters. Start with the same validation identities for controls and checkpoint.

```sh
module=backend.Research.rl_environment.discovery
python -m "$module.readiness" --start 6100 --count 16
python -m "$module.pilot" --model "${MODEL_ID:?}" --revision "${MODEL_REVISION:?}" \
  --port 30000 --start 6100 --count 16 --budget 2048
```

Each episode has a total completion budget, a 512-token action cap and the normal 18-action limit. The pilot logs input and output tokens, inference time, malformed actions, all runner errors, effort, returns, truncations and the three grades. It sends the public dialogue to the loopback endpoint and stops before sending the terminal result. Keep reports outside the policy context. Only training-split trajectories belong in optimization. The pilot does not update weights.

## Reproducible splits and grading

The versioned [split map](splits.py) allocates disjoint blocks of one million equipment identities. An index in train, validation and test denotes three different machines. The export command only uses train. Validation controls use reproducible public draws. Do not report their results as private scores. Preserve the complete signed cohort, including incomplete episodes.

```sh
umask 077
python -m "$module.evaluate" --count 32
openssl rand 32 > "$work/runner"
openssl rand 32 > "$work/evaluator"
python -m "$module" reference --split test --count 32 \
  --runner-key "$work/runner" --output "$work/signed.json"
python -m "$module" grade --runner-key "$work/runner" \
  --evaluator-key "$work/evaluator" --submission "$work/signed.json" \
  --output "$work/report.json"
```

These local commands test the protocol. In an actual campaign the trusted runner holds the signing key. The separate evaluator holds the draw key and can authenticate submissions. Keep the simulator source, both keys, reports, trial files and command-line arguments inaccessible to untrusted policies. Bridge only the JSON stream. Use isolated accounts or hosts. Importing Python objects into an untrusted process provides no isolation.

The evaluator authenticates before replay, reconstructs artifacts, checks budgets and counters, rejects mixed or duplicate identities, and binds a protected key path to one submission digest. Regrading that submission reuses the same draws. Protect the sidecar and prevent copying or reusing key material. The sidecar is not a global key registry. Require both the acceptance and final cohort to pass. Use new reserved indices for later model evaluation. Keep version, dependencies, seed ranges and split assignments with each report.

See [current evaluation and remaining limitations](SCORING_V2.md).
