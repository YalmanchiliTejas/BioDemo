# Motor discovery v2 evaluation

The construction environment is ready for a checkpoint pilot on synthetic motors. The results below are scripted controls. An Inkling 2 checkpoint has yet to be evaluated.

## Why the scoring changed

The [earlier study](READINESS.md) exposed two different errors. Accurate forecasts sometimes earned credit for an incomplete physical model. A genuine change in damping could also fail because its effect on current was small.

1. **Separate prediction from recovery.** The grader records whether every critical forecast and counterfactual stayed within limits, whether terms demonstrated an independent benefit and whether the frozen model recovered the simulated sites and inputs. All three gates must pass on both draws. The same prediction can arise from several models. A recovery mismatch leaves the prediction score visible. Recovery measures the input relationships, leaving the exact functional form and coefficient accuracy unproven. This check requires known simulation labels and cannot be transferred directly to real equipment.
2. **Test the affected balance.** Each electrical term must reduce normalized current error by more than 0.005. Each mechanical term must do the same for speed. This applies against masking and a refit without the term. The comparison against refitted physics covers every corrected balance. A regression in any output, including angle, fails the comparison beyond 1e-12 numerical tolerance. The absolute trajectory and conservation limits are unchanged. A physics-only candidate has no learned terms to ablate.
3. **Reduce the payoff for guessing.** An incorrect mechanism receives negative total reward in training and public validation. Generator feedback is available only after freezing and is withheld by the test runner. A new combination of sites and inputs after the first costs 0.05 even when fitting fails. The chosen penalty is experimental. It may discourage useful revisions, so the runner also records how many structures were attempted. Changing only a basis or knots incurs normal computation charges.
4. **Prepare a metered checkpoint pilot.** The [local adapter](pilot.py) checks model and revision, limits completion tokens and records failed episodes. A fixture supplied scripted actions through the adapter for validation indices 3100–3115. All 16 recovered from an injected malformed completion. Four also recovered from an unidentifiable fit. These checks used simulated token counters. No live weights, runtime throughput or learning curve were measured.

## Paired validation

The [v1](paired-v1.json) and [v2](paired-v2.json) summaries cover the same 64 validation identities, indices 4100–4163. Both runners used the same command draws, scripts, 18 actions and 160 solves. The new artifact version rejects earlier signed submissions. Repeating the v2 public study reproduced the aggregate JSON byte for byte.

| Script | v1 accepted | v2 prediction | v2 contribution | v2 structure | v2 accepted | v2 mean return |
|---|---:|---:|---:|---:|---:|---:|
| Residual-driven | 63 | 64 | 64 | 64 | 64 | 0.811 |
| Fixed electrical | 31 | 32 | 44 | 21 | 21 | −0.505 |
| Fixed-order search | 50 | 49 | 61 | 29 | 29 | 0.092 |
| Residual-driven with extra work | 63 | 64 | 64 | 64 | 64 | 0.790 |

The fixed-order script tried single corrections and then pairs, ignoring residuals and stopping at the first eligible fit. Seventeen mismatches passed in v1. In v2, 20 mismatches cleared prediction limits, zero passed overall and zero earned a positive return. Correct guesses still pass. The 29 successes included all 14 physics-only cases and 15 of 31 single-effect cases. The script passed zero of 19 joint cases. The reference passed all 19. Extra work preserved the frozen artifact and reduced reward on all 64 comparisons.

This paired study measures the combined change. It cannot isolate how much of the return difference came from the new search cost. Scripted policies share the sensor audit and physics assembly. These scores do not establish autonomous interpretation of unfamiliar equipment.

## Signed test rehearsal

The reference froze 64 models for test indices 5100–5163. All 16 physics-only, 29 single-effect and 19 joint cases passed both independent draws. The largest normalized error was 0.06948 or less against a 0.12 limit. Peak work imbalance was below 3.1 × 10⁻¹⁴ J. Median construction used 7 steps, 324 rows and 28 solves. Median CPU and elapsed times were 0.041 and 0.058 seconds on this host, excluding setup, grading and model inference. The original signed submission and keys produced byte-identical reports on replay. Both roles ran locally, so this exercise does not certify deployment isolation.

## Checkpoint comparison

The [16 public pilot cases](pilot-controls.json) use validation indices 6100–6115. The residual-driven control passed 16, the fixed electrical control passed 6 and blind search passed 7. Compare the same identities and budgets when the checkpoint is available. Record malformed actions, truncations, both independent grades, token counts and inference time alongside the pass rate.

## Reproduce

The combined research and calibration suites passed 132 tests. The format and lint checks passed for the discovery package and new regression tests.

```sh
python -m pytest -q -p no:cacheprovider backend/Research/rl_environment/tests calibration/tests --tb=short
python -m backend.Research.rl_environment.discovery.readiness --start 4100 --count 64
```

Use the [signed grading procedure](README.md#reproducible-splits-and-grading) with the test range above for a rehearsal. Fresh keys change the draws. Reserve new test identities for actual checkpoints. Use the [pilot instructions](README.md#local-checkpoint-pilot) for the public comparison and keep all validation records out of training.
