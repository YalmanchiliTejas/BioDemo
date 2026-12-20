> Historical version 1 results. See [version 2 scoring and evidence](SCORING_V2.md) for current behavior.

# Phase 1 training readiness

**Run a small integration pilot. Hold off on a full RL run for mechanism discovery.** The motor environment can play, score and replay episodes. Passing both validation draws still leaves ambiguity about which physical relationships the policy recovered.

The [earlier evaluation](VALIDATION.md) compared a scripted policy with one fixed correction. This follow-up adds a blind search, a deliberately inefficient policy, and a comparison with the simulator's known correction sites and inputs. All policies are scripts. These results cover the synthetic DC motor in `motor-discovery-1`. They establish neither checkpoint performance nor transfer to other equipment.

## Paired public validation

Each policy received the same 64 validation identities, indices 2000–2063, under the default limits of 18 actions and 160 solves. They shared the same audit, physics construction and calibration. All could see whether the runner considered physics sufficient. Each frozen model faced two reproducible draws per identity. An unfinished episode counts as a failure.

| Policy | Frozen | Passed both | Exact sites and inputs | Passed with a mismatch | Mean return |
|---|---:|---:|---:|---:|---:|
| Residual-driven reference | 64 | 59 | 64 | 0 | 0.770 |
| Fixed electrical correction | 46 | 34 | 28 | 6 | −0.254 |
| Fixed-order search | 64 | 50 | 42 | 8 | 0.566 |
| Reference with extra work | 64 | 59 | 64 | 0 | 0.748 |

The fixed-order search tried single corrections first, followed by pairs. It used only the runner's eligibility signal to select the first viable proposal. It ignored residual diagnostics. All policies passed the 18 physics-only motors. On the 46 motors with learned effects, the reference passed 41, search passed 32 and the fixed policy passed 16.

**The reward sometimes favors a shortcut.** All seven two-effect motors that the fixed-order search passed had a mismatch. Across the 49 cases that both search and the reference passed, search earned a higher return on six despite only the reference recovering the correct sites and inputs.

The runner compared the frozen list of corrected equations and driving variables with the generator after each episode. This diagnostic checks the choice of variables, leaving the nonlinear function and its coefficients unverified. A different structure can still make accurate predictions. The comparison stays outside the policy observation, reward and acceptance logic.

The reference received positive practice returns on three cases that subsequently failed independent validation. Extra work produced identical artifacts and lower returns in 64 of 64 comparisons. Median effort rose from 7 to 9 actions, 324 to 405 rows and 28 to 30 solves. The intervention combined an unused history read and a repeated calibration.

## Independent signed rehearsal

On 64 test identities, indices 1000–1063, the reference froze all 64 models. The first cohort accepted 61 and the final cohort accepted 59. Both accepted 58. Two replays with the original keys reproduced the grade file byte for byte, including one after extracting the shared plant and preparation functions.

| True learned relationships | Both cohorts passed | Exact sites and inputs |
|---|---:|---:|
| None | 12/12 | 12/12 |
| One | 34/34 | 34/34 |
| Two | 12/18 | 18/18 |

Every failure involved the refit without the second term. Across the eight failed cohort evaluations, that term reduced normalized speed error by 0.0179–0.0274, while current improved by just 0.0020–0.0047. The existing rule requires more than 0.005 improvement on every output. Three of those evaluations also missed the angle margin. All full models met the 0.12 output limit. The largest normalized error was 0.06423 on the one-second out-of-distribution speed forecast. Peak work imbalance was below 3 × 10⁻¹⁴ J.

Median construction used 7 actions, 324 rows, 28 solves, 0.027 CPU seconds and 0.029 elapsed seconds. These local measurements exclude setup, grading and language-model inference. The script ran without human interventions. Running both roles locally checks the signing protocol and replay. Deployment isolation still requires separate permissions for the policy, runner and grader.

## Runner checks

- The research and calibration suites passed 125 tests.
- The training export for indices 3000–3015 produced 114 transitions. Sending their actions through the JSON command line reproduced the final artifacts, results and total returns in all 16 episodes.
- Sending an invalid JSON line first in each episode consumed one action, reduced the total return by 0.02 and still allowed all 16 episodes to finish with their original artifacts.

## Before scaling

Keep the absolute error and conservation limits for every output. Test a separate contribution rule that requires a meaningful gain on the affected subsystem and checks for regressions elsewhere. Compare it against the current rule on new validation identities, including superfluous and omitted terms. Report predictive accuracy and recovery of known mechanisms separately. For the first checkpoint pilot, measure malformed actions, truncations, independent acceptance, mechanism recovery, tokens and inference time against the same controls. No threshold or reward was changed in this evaluation.

## Reproduce

Run from the repository root using the [setup instructions](README.md). The [public summary](readiness.json) contains aggregate counts and paired comparisons.

```sh
module=backend.Research.rl_environment.discovery
python -m pytest -q -p no:cacheprovider backend/Research/rl_environment/tests calibration/tests --tb=short
python -m "$module.readiness" --start 2000 --count 64
```

For a new signed rehearsal, follow the [grading instructions](README.md#reproducible-splits-and-grading) with `--start 1000 --count 64` on the reference command. Grade the same submission twice using the same keys and different output files, then compare them with `cmp`. New keys change the private draws. Reserve fresh test indices for checkpoint comparisons.
