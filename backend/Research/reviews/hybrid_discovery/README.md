# Hybrid construction review

The [standalone environment](hybrid-discovery.zip) includes the runnable prototype, public demonstrations, policy instructions, six tests and original benchmark probes. Extract the archive and run the commands below from its hybrid_discovery directory. The [review evidence](REVIEW.md) covers the existing constructor. Its implementation is unchanged.

The training job is to construct a model from an instrument map, a shaft schematic, nameplate values and a small historian. The policy gets no explicit plant type, number of missing relationships or test labels. The runner owns the simulator, parameter optimizer, reward and subsequent grading. This is a separate experiment from the repository constructor. Keep the two benchmark versions and scores separate.

## Start

Use Python 3.11 or newer with NumPy and SciPy. Run from the extracted directory.

```sh
python -m pip install -r requirements.txt
python -m unittest -v test_bench
python run.py reference --seed 7
python episodes.py --start 0 --count 16 > training.jsonl
python evaluate.py
```

For the prepared review machine use `/private/tmp/arena-bench-review/env/bin/python`. The example export groups related transitions by seed. Send the observation and prior public context to the policy. Keep group IDs, metrics, future actions and later transitions out of the prompt. The script produces demonstrations, including revisions. It does not optimize model weights. Reserve the evaluation seed range 100–131, and use fresh unseen seed ranges for a subsequent study.

## Policy interface

Launch `python run.py interact --seed 4` on the trusted runner. Read the first JSON observation. Write one action object per line, and read one JSON transition per action until done. Retain the initial observation and relevant tool results in the model context. The action budget is 18. In a trusted Python rollout worker the equivalent API is `env = Episode(seed)`, `env.observe()`, `env.step(action)`. Allocate a new episode for every reset. See the small public script in run.py for a complete policy.

1. **Inspect and audit.** The initial manual and schematic include L, J, K and k in that order. Read pages using `{"tool":"read","batch":"B0","start":53}`. Each page contains up to eight samples. History includes command U in V, external torque d in N m, current i in A, speed w in rad/s, angle q in rad and a phase code. One sample is 0.05 s. The angle encoder samples every eighth tick. Map the six tags with `audit`. Supply `tags` keyed by u, d, i, w, q, phase, `states` as [i,w,q], `sparse` as q, `phases` as [drive,brake,coast] and `lead` as 0 or 1. Infer the offset by comparing the command release with the phase transition.
2. **Assemble.** Select `laws` containing the inductor, rotor and shaft equations. Include spring when supported by the drawing. Assemble and audit actions clear downstream results.
3. **Calibrate.** Example `{"tool":"calibrate","batches":["B0","B1","B3","B4"]}`. Select three to five histories. Optional `fixed` maps i or w to a known resistance or damping coefficient. The solver fits bounded linear coefficients from measured midpoint balances. Sparse encoder gaps stay missing. Integration of speed supplies angle for the spring. A singular or ill-conditioned fit returns a diagnostic.
4. **Triage.** Send `{"tool":"triage"}`. Each fold excludes one whole batch from fitting. The response describes clock or structural problems, or reports output and phase errors with residual associations. These associations are hints, not ground truth. A sufficiently accurate physical model can proceed directly to freeze.
5. **Learn and revise.** A proposal defines where the learned relationship enters the ODE, its predictors, regression basis and knots. Example for a speed-dependent electrical loss

```json
{"tool":"learn","terms":[{"port":"i","inputs":["w"],"basis":"spline","knots":[0.45,0.95,1.55]}]}
```

Choose electrical loss i or mechanical loss w. Choose one to three inputs from i, w, u and d. The feature is their Euclidean norm after scaling each by one SI unit. Use one to six increasing knots in [0.1,12] with spline ramps or Gaussian radial functions (`rbf`). The bounded regression learns coefficients jointly with the free physical coefficients. Each term is a nonnegative change in resistance or damping, applied inside the balances. This supports zero to four learned relationships. It cannot invent an arbitrary equation or correct a missing energy source. The true nonlinear laws are separate smooth functions evaluated by a finer Runge–Kutta simulator. The candidate uses an implicit midpoint integrator.

Each term must earn more than 0.005 normalized RMSE on every output under both removal and independent refitting of the remaining terms. The physics refit is also required. A single term's reduced refit is physics. Work imbalance above 1e-7 J rejects a trajectory. The public return names weak comparisons. Revise the inputs, remove unsupported terms, simplify knots, revisit physics or gather a different batch selection. A failed fit never earns a new artifact.

6. **Estimate and freeze.** The optional `{"tool":"estimator","method":"ekf"}` filters available prefix measurements. Default open mode integrates from rest. Use `{"tool":"freeze"}` to close the episode. Only public practice results return to the learner. Abandon with `{"tool":"stop"}`.
7. **Independently validate.** Keep both keys and all evaluator outputs inaccessible to the policy. Use separate accounts or hosts for untrusted policies. The grader checks the signature and deterministically replays the actions before creating independent acceptance and final cohorts. Each includes an unseen command history, an out-of-range command and faster disturbance, and an intervention paired to the same base. Reports separate electrical current, shaft speed and angle. Fixed horizons are 0.5, 1 and 2 seconds. Output scales are 3 A, 3 rad/s and 6 rad. A worst normalized error above 0.12 blocks acceptance. Require both cohorts to pass. These checks address new trajectories on the same machine.

```sh
umask 077
work=$(mktemp -d)
openssl rand 32 > "$work/runner"
python run.py reference --seed 7 --runner-key "$work/runner" --trial "$work/trial.json"
python run.py grade --runner-key "$work/runner" --trial "$work/trial.json" > "$work/grade.json"
```

For a policy process substitute interact for reference and bridge only stdin/stdout. The grade command generates fresh random draws every run. Treat private grading as a one-shot external operation. This prototype has no durable campaign ledger, no OS sandbox, and no protection against a policy given access to the simulator code or a trusted runner's files. Only hand an external model the JSON stream. The in-process API is for trusted policies. Do not choose a best draw or use grade reports as training data.

## Training signals and limits

The default `reward` follows the prior potential and terminal scoring pattern. A legal action costs 0.005, an error costs 0.02 and abandonment gives −2 before costs. Intermediate prediction, time and data weights are 0.70, 0.15 and 0.15. Their potential differences telescope. For an accepted model terminal quality uses the worst critical error and a 0.5 + 0.5/(1 + error) transform. This prototype does not reproduce the entire repository grader.

For efficiency experiments select `effort_reward` instead of summing the two signals. It subtracts the incremental loss in two utilities, 0.15/(1 + batches/4) and 0.15/(1 + coefficient solves/32). This is a separate experimental objective. The 32-solve reference is a design choice near the scripted one-term workload. Solve count is a compute proxy. Report CPU, elapsed time, rows, actions and fits independently. Human actions are unknown by default. Token accounting, human assistance and provider charges belong in the external runner. No time or compute claims include LLM inference.

The prototype tests a single coupled electrical and mechanical equipment family with two shaft configurations. Its structure and state vocabulary are small. It discovers constrained loss functions within an explicit function space. A physically plausible alternative may predict well without identifying the unique underlying law. The recovery comparison uses a scripted policy, and the simple control always attempts electrical loss driven by current when triage requests learning. Both receive the same equipment and physics-only decisions. See evaluation.jsonl for one paired run. Failure on seed 118 merits retention. On a separate deterministic diagnostic draw the second term improved current error by 0.004707, below the 0.005 margin. Those figures can vary across draws. There is no autonomous general engineering or checkpoint training claim.

## Files for a pilot

Use POLICY.txt with the JSON stream as an initial instruction for a compact text policy. demonstrations.jsonl contains 112 public transitions from seeds 0–15. All 16 groups replayed to accepted practice submissions. The reference policy is deterministic for a given public dataset. Keep the raw action history, including unsuccessful proposals, if using the data to learn revision. The six prototype tests check term selection, clock and structural revision, rank deficiency, effort accounting, signed replay, estimation and action limits. REVIEW.md describes the four reproduced problems in the original constructor. astra.py and sol.py run against that original source tree.

This directory is a standalone design probe. No existing constructor, evaluator, deployment or training configuration depends on it.
