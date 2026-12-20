> Historical version 1 results. See [version 2 scoring and evidence](SCORING_V2.md) for current behavior.

# Phase 1 verification

The assessment covers the existing synthetic motor and the earlier stage and circuit comparison controls. All policy runs used scripts. No checkpoint was trained or measured. No new equipment was generated from assumed pharmaceutical specifications.

## Results

| Check | Observed result |
|---|---|
| Research and calibration tests before integration | 90 passed |
| Research and calibration tests after integration | 120 passed |
| Training export, indices 0–15 | 112 transitions from 16 groups reproduced the same results and undiscounted returns |
| Public validation, indices 0–31, residual-driven policy | 32 submissions, 30 passed both draws |
| Same public validation, fixed electrical proposal | 18 submissions, 13 passed both draws |
| Independent signed test, indices 0–31 in the separate test split | 32 submitted, 31 passed acceptance, 31 passed final, 30 passed both |
| Replay of signed batch using the same protected draw key | Byte-identical grade report |

The two public misses were instructive. On validation index 18, refitting without the second correction increased current error by only 0.002623 on acceptance. On index 22, the same comparison gained 0.003866 on the final draw. Both missed the 0.005 margin. Keeping the original threshold exposed sensitivity to the draw. An incomplete submission remains a failed episode in the denominator.

The independent test used new equipment identities and private draws. Seven artifacts used physics alone, 20 included one term and five included two. The two failed test episodes each missed an individual reduced-model comparison in one cohort. Median construction used seven actions, 324 historian rows and 28 coefficient solves. Median CPU and wall time were about 0.024 seconds each on this machine, excluding simulator setup, grading and LLM inference. The maximum recorded work imbalance was below 3 × 10⁻¹⁴ J. Conservation checks the discretized balance and cannot establish that a chosen model is unique.

## What changed since the review

- The training environment is a package with an interactive JSON runner, public demonstration export, public controls and offline grading. The archived ZIP remains a historical prototype.
- A sensor page is required for the motor clock audit, together with the observed current. The comparison constructor requires a release page in a fitted batch. Access alone does not prove reasoning. The evidence-driven and fixed controls both get the runner's physics-only decision.
- The policy may choose the corrected balance, input signals, number of terms, feature family and knots. Four constrained function families replace the single fixed menu as the training task. The motor grammar still limits the available state equations and correction sites.
- Training charges distinct data and fitting work, including failed proposals. The earlier constructor now preserves the action limit and recorded reward during demonstration export. The motor export records transitions as they happen.
- The evaluator authenticates the complete submission, reconstructs the frozen model, checks counters and separation, and binds the private key path to one batch. Both private cohorts must pass. The runner and key store still need separate access controls.
- Catalog tests cover units, signs, invalid values, equal terminal differences, conservation at a shared bin boundary, limiting cases and the policy interface. These arithmetic tests do not validate any new machine.

## Reproduce

```sh
python -m pytest -q -p no:cacheprovider backend/Research/rl_environment/tests calibration/tests --tb=short
python -m backend.Research.rl_environment.discovery.evaluate --start 0 --count 32
```

See the [run guide](README.md) for the private campaign. Use fresh key material for a new campaign. Replaying a signed batch with its original keys and a new output path repeats the same draws. New keys can change the number of accepted models. These test indices have been used for this engineering rehearsal. Reserve different indices for a later checkpoint comparison.
