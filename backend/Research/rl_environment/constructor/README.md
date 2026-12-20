# Stage and circuit comparison baseline

For Phase 1 training use the [discovery environment](../discovery/README.md). This older scripted control retains the small fixed correction menu so that it is possible to compare it with discovery. The runner now requires a sensor page spanning the release from a fitted history. The script reads row 53 onward and checks the clock before calibration. Regenerate demonstrations for the updated reward and observation contract.

The first policy builds a frozen digital twin from a short manual, a text schematic and sampled data. It can retry earlier decisions. It cannot perform investigations, issue commands to hardware or read evaluator outcomes. A future decision specialist can consume the frozen artifact through [forecast](validation.py). The existing [thermal and water curriculum](../TWIN_CURRICULUM.md) remains available.

This package supports two synthetic classroom rigs only. It includes no biological process models or production recipes. The two rigs share second-order mathematics. Success here establishes that the training loop works on those rigs. It does not demonstrate unrestricted equation discovery or generalisation across industries.

## Run a training rehearsal

Run these commands from the repository root in a Python environment with the calibration test dependencies.

```sh
python -m pip install -e 'calibration[test]'
python -m pytest -q backend/Research/rl_environment/tests/test_constructor.py
module=backend.Research.rl_environment.constructor
work=$(mktemp -d)
python -m "$module" reference --seeds 1 2 7 11 31 53 \
    --demonstrations "$work/actions.jsonl" --output "$work/trials.json"
```

These commands exercise both single and joint corrections. Construction artifacts now use `bench-construction-v2`. The simulator, command histories and integration method changed. Regenerate trials, signatures and demonstrations for this version. Use the original implementation to replay older signed trials.

The public examples contain a compact prompt, action, scalar reward and termination flags for each step. Group by rig and seed. Use distinct seeds for training and evaluation. The reference policy is a scripted control. Its failed attempts and revisions are part of the recorded trajectory. Filter on the step outcome before treating an action as an imitation target.

For RL, instantiate a fresh episode per task. Consume the undiscounted return. The policy receives only the observations and rewards.

```python
from backend.Research.rl_environment.constructor.episode import Episode
from backend.Research.rl_environment.constructor.rigs import public_task

env = Episode(public_task('stage', 11))
obs = env.reset()
step = env.step({'tool': 'inspect'})
print(step.observation['result']['schematic'])
```

For an external policy, use a trusted runner with JSON lines on standard input and output.

```sh
python -m "$module" interact --rig circuit --seed 31 --output "$work/interactive.json"
```

For an Inkling 2 Small Base checkpoint served locally, the adapter uses text completions. Supply the model ID registered by your server. It must expose `/v1/completions` and report generated token counts. Optional `--recurrent-depth` also checks the existing server metadata and per-generation counters. The adapter runs inference. Training weights requires a separate optimizer.

```sh
python -m "$module" agent --endpoint http://127.0.0.1:30003 \
    --model "$SERVED_MODEL_ID" --token-budget 4096 --seeds 101 102 \
    --output "$work/policy.json"
```

## Public action contract

Each response gives the remaining action budget and legal tools. The default limit is 24 actions. See [Action](episode.py) for field names and [the adapter](policy.py) for prompt formatting.

| Tool | Inputs and effect |
|---|---|
| `inspect`, `catalog` | Read the manual, drawing, port units, ratings, possible state names and equation IDs. |
| `read` | Choose a public `batch` and optional `start` row. Inspect eight samples and whole-batch sensor counts. |
| `audit` | Supply `audit` with the command `u`, independent disturbance `d`, ordered states `x`, ordered instrument tags `y`, sparse tag, relay, phase names and command lead in ticks. |
| `assemble` | Choose IDs for storage, balance, restoring term, loss and drive in `assembly`. Incompatible units fail immediately. |
| `calibrate` | Choose three to six distinct `batches` (default all six) and optional `fit.free` parameters. Fix a known loss with `fit.fixed_loss` and remove it from the free list. |
| `triage` | Refit leaving out one batch at a time. Inspect per-phase and per-target errors, clock disagreement and fold diagnostics. |
| `hybridize` | Select `kind` as `serial`, `bounded` or `joint`. Inspect per-term gains and revise a failed fit before freezing. |
| `estimator` | Select `method` as `open` or `ekf`. The extended Kalman filter uses only the available prefix and skips missing measurements. |
| `freeze`, `stop` | Submit an eligible model or end an incomplete episode. Earlier edits invalidate downstream candidates. |

The relay records excitation, hold and release. An independent clock offset affects the logged command only. A release mismatch sends the agent back to audit. An omitted restoring term or drive lag sends it back to assembly if calibration has passed. These are explicit checks against the drawing. Residuals alone cannot establish a unique cause. The agent sees the diagnosis and decides how to revise the model.

## Model and evidence

| Group | Voice-coil stage | Series RLC bench |
|---|---|---|
| Internal states `x` | Position, velocity, filtered force | Capacitor voltage, current, filtered source voltage |
| Recipe `u` | Programmed force | Programmed source voltage |
| Disturbance and parameters `d` | External load, mass, spring stiffness, loss, drive lag | Voltage offset, inductance, capacitance, resistance, source lag |
| Measurements `y` | Encoder, sparse tachometer | Voltmeter, sparse ammeter |

The audit maps the time-varying part of `d` to a tag. Fixed quantities come from the nameplate and the calibration record. The drive is unmeasured. The rig starts at rest. Forecasts assume an announced command and disturbance schedule. The disturbance is an external input, not a predicted quantity.

[MIT's differential equations lecture](https://ocw.mit.edu/courses/18-034-honors-differential-equations-spring-2009/5143aa0eeba318f53ff7fc53c150b585_MIT18_034s09_lec07.pdf) motivates the force and circuit balances. In [Section 2 and Figure 2 of the Frontiers review](https://www.frontiersin.org/journals/chemical-engineering/articles/10.3389/fceng.2023.1157889/pdf#page=3), a serial hybrid feeds a learned relationship into a mechanistic model. A parallel hybrid combines separate predictions. [Rackauckas and colleagues](https://arxiv.org/abs/2001.04385) describe learned terms inside differential equations.

All three choices use a serial architecture. Learning here means fitting bounded coefficients of known functions inside the physical balance. The calibration optimizer estimates the selected coefficients and free physical parameters together. For the moving stage, the textbook loss is proportional to speed. Two additional effects can increase resistance with speed and add an opposing force that levels off. The circuit uses current and voltage in the same roles.

- `serial` learns a nonnegative, rate-dependent increase in the loss coefficient. The increase is bounded by the learned weight.
- `bounded` adds a saturating opposing force or voltage. Its magnitude cannot exceed the learned weight.
- `joint` adds both corrections. The artifact stores the coefficient increase as `weight` and the saturating amplitude as `saturation`. Each single-term artifact uses `weight` for its chosen function.
- Both functions use the signed rate divided by 1 m/s or 1 A. The fitted weights lie between zero and two in the units of their respective terms.

For example, after triage indicates unexplained dynamics, submit `{"tool":"hybridize","kind":"joint"}`. For a signed rate `v` and normalized rate `z`, the joint loss is

```text
loss(v) = b v + weight × v × |z| / (1 + |z|) + saturation × tanh(3z)
```

This loss enters the force or voltage balance before integration. All three terms oppose motion or current. The opposing contributions can look nearly linear on a narrow range. A successful parameter fit alone gives insufficient evidence for both terms.

Every task offers four lower-command histories (B0–B3, amplitude 1.25–2.1) and two higher-command histories (B4–B5, amplitude 6–7), in N or V. The reference script starts with B0, B1, B4 and B5. If all correction choices fail, it makes one predefined revision using B2, B3, B4 and B5. This reuses the two high-command batches. Treat the second pass as model selection and reserve independent draws for evaluation. A policy can choose other subsets. Recalibrating on new batches charges all distinct batches accessed. The independent evaluator draws new low and high batches and a shifted regime with amplitude 8–9 and faster disturbances. The [paired experiment](VALIDATION.md#joint-loss-experiment) compares equal-sized histories.

The calibration gate checks solver convergence, parameter bounds, local sensitivity rank and a condition limit of 10,000 after scaling by the allowed parameter ranges. This is a local numerical check. It cannot prove global identifiability. A second linear loss is intentionally confounded with the first. Missing readings never become calibration labels.

Each public fold refits all free coefficients without the held batch. Across the held batches, both outputs must improve over the physics refit by more than 0.005 normalized RMSE. The grader checks mechanical or electrical stored energy against input work and dissipation at each forecast step. The maximum permitted imbalance is 0.000001 J. The independent generator uses a finer Runge-Kutta integration. The candidate takes two implicit midpoint steps per sensor interval and checks the work balance on both steps. This reduces numerical error that can obscure small contributions.

For each included correction, the runner measures the error increase when it removes only that term. It measures it again after refitting the remaining parameters on the same training folds. Each increase must exceed 0.005 on **each** output. A joint proposal with four batches requires 13 optimizer calls, including eight reduced fits. The report identifies the excluded batch and any active bounds. A simpler comparator can land at zero weight if all other fit checks pass. That boundary solution represents the linear limit. A candidate touching any parameter bound cannot freeze. The action returns a revision suggestion and loses its prediction potential. A failed gate establishes insufficient evidence on the selected data and leaves the agent free to simplify or revise the batch selection.

The initial interval radius uses the 95th percentile of absolute out-of-fold errors with a floor of three sensor standard deviations. Outside the training envelope the radius grows with squared peak command amplitude relative to training. This heuristic requires separate coverage and width checks on shifted conditions. It gives no statistical coverage guarantee.

## Locked evaluation and handoff

On a trusted runner, sign the entire batch with a random key of at least 32 bytes. Supply that key to the evaluator. Keep the evaluator's separate random key, sidecar and reports inaccessible to the policy. Use separate process accounts or hosts for untrusted policies. Importing Python objects in one process provides no security boundary.

For a disposable local protocol check, create both keys under the temporary directory. Use new keys for each private evaluation campaign.

```sh
umask 077
openssl rand 32 > "$work/runner"
openssl rand 32 > "$work/evaluator"
python -m "$module" reference --seeds 1 2 7 11 31 53 --runner-key-file "$work/runner" \
    --output "$work/signed.json"
python -m "$module" grade --submission "$work/signed.json" \
    --runner-key-file "$work/runner" --key-file "$work/evaluator" --output "$work/report.json"
```

For a reproducible public fixture, use `--smoke` in place of `--key-file "$work/evaluator"`. Private grading authenticates the batch and replays every action before deriving the acceptance and final draws. A digest sidecar binds the key path to the submitted batch. Protect that record against deletion and key reuse. Each report separates unseen batches, a shifted command and disturbance regime, and a matched intervention pair. Both branches share observations through the intervention. The grader checks the branch and its difference from the base. It scores forecasts at 0.5, 1 and 2 seconds and records errors by variable, subsystem and horizon.

The grader independently masks the correction, refits physics, masks the physical dynamics at the same initial state and refits an autoregression with external inputs. Each corrected target must beat both physics comparisons. At least one critical target must beat both comparisons without physical dynamics. Joint artifacts also require four per-term comparisons on each cohort. The grader masks each term separately and refits each reduced model using the public training data only. Every learned comparison must clear 0.005 normalized RMSE on each target. This gives the simpler model priority whenever the extra term lacks independent support. A critical target failure blocks acceptance. Both independent cohorts must pass.

The [existing reward implementation](../twin/curriculum_rewards.py) supplies the time, data and prediction potential and the audited terminal score. Submission replaces the potential with the independent public practice reward. The [effort charge](../construction_cost.py) also deducts the incremental cost of distinct batches and optimizer calls from each reward. This cost survives submission. The step costs are 0.005 for legal actions and 0.02 for errors. Truncation or abandonment earns −2 before costs. Held-out scores never return to the learner. Construction has no decision utility. The report records elapsed and CPU seconds, public batches, rows, fits, human interventions and token coverage separately. Reading a page also returns whole-batch counts, so access charges the whole batch. Unknown human effort and provider cost remain null. Explicit `--manual` counts operator actions.

The signed trial contains the fitted model, ordered mapping, clock alignment, selected batch IDs, calibration plan, interval radii, estimator, and task and catalog digests. Use `Artifact.model_validate` and `forecast` in [validation.py](validation.py) with synchronized bench observations. A downstream policy should receive the verified artifact and permitted observations only.

See [validation results](VALIDATION.md), [design choices](PLAN.md), [decision log](decisions.tsv) and [regressions](../tests/test_constructor.py).
