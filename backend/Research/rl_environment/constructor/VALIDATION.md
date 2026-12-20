# Historical construction specialist validation

These measurements predate the Phase 1 effort charge and sensor evidence requirement. See the [current evaluation](../discovery/VALIDATION.md).

This run checked whether a policy can use public evidence to assemble and freeze models of two synthetic classroom rigs. The [run guide](README.md) lists the commands. All results here use a scripted control. The completion adapter test used a stub with token accounting. No model checkpoint was loaded or trained.

## Joint construction results

All 90 tests passed across the research and calibration suites. The [run guide](README.md) includes the signed rehearsal. Use fresh keys for private draws. The tests include rejection of edited weights, failed correction proposals, active bounds, replayed fit counts and incomplete evidence.

```sh
python -m pytest -q -p no:cacheprovider backend/Research/rl_environment/tests calibration/tests --tb=short
```

On the stage and circuit, seeds 1, 2 and 7 required two terms. Seeds 11, 31 and 53 required one. The reference used only public observations and the same initial selection of four batches on every task.

| Signed rehearsal | Joint | Single term |
|---|---:|---:|
| Models frozen | 6 | 6 |
| Public practice passed | 6 | 6 |
| Private acceptance passed | 6 | 6 |
| Separate private final draw passed | 6 | 6 |
| Comparisons per private cohort | 8 | 4 |

Each private cohort contained fresh lower and higher commands, a shifted regime and a matched intervention pair. The minimum gain for any individual joint term over its mask or reduced refit was 0.0110 normalized RMSE across 96 comparisons (six models, two cohorts, four variants and two outputs). The worst critical error over all models and fixed horizons was 0.01552. The peak work imbalance stayed below 1.4 × 10⁻¹¹ J. These selected synthetic cases establish that the construction and grading protocol works. They do not measure the success rate of a trained policy.

All 145 public actions matched the demonstration export. The total return on each trial matched its practice score less action costs. Each construction used 324 historian rows, 9–15 actions, 11–29 fits and 0.87–2.91 process CPU seconds on this run. The script used zero manual actions and zero inference calls. Evaluation time is separate.

## Why a harder check initially failed

The original 85 regressions passed. A separate probe asked whether each of two corrections improved both outputs after fitting the best remaining coefficients. The original training commands covered a small range. Over that range a linear coefficient and one nonlinear term could approximate the combined loss. In two of the six mixed controls the linear coefficient also hit its lower bound in at least one fold. A successful optimizer and a small work residual could not establish a second contribution.

## Joint loss experiment

Run the [paired public diagnostic](../examples/check_constructor_terms.py) from the repository root.

```sh
python -m backend.Research.rl_environment.examples.check_constructor_terms > joint-loss.jsonl
```

The probe uses seeds 11, 31 and 53 on both rigs. It compares the original single-effect plants with controls containing both effects. The controls share equations with the fitted model, integrate at finer resolution and preserve sensor missingness with fresh noise. For each pair, the number of batches, sensor cadence, noise sequence and 0.005 margin stay fixed. Only the last two command histories change. The signed rehearsal above uses the separate Runge–Kutta simulator with different loss functions and perturbed coefficients.

| Data generating model | Joint passes with B0–B3 | Joint passes with B0, B1, B4, B5 |
|---|---:|---:|
| One nonlinear effect | 0/6 | 0/6 |
| Both nonlinear effects | 0/6 | 6/6 |

For each mixed control take the smallest gain across both outputs and both single-term refits. With the lower commands the best such gain was 0.000134. With the wider commands the smallest was 0.00623. The diagnostic also records five public shifted trajectories per fitted pair. These draws are excluded from model selection.

## Extra public stress check

The check used both rigs with seeds 17, 19, 20, 25, 27, 28, 30 and 101–105. Initially 20/24 passed practice. In two cases a single term failed the independent practice comparison. In two others no candidate qualified. Taking two midpoint steps per sample raised the result to 23/24. The extra computation reduces integration error near the contribution threshold. The threshold and reward weights stayed fixed.

The remaining stage trial on seed 28 improved velocity by about 0.0046 against physics, below 0.005. The reference now tries one predetermined alternate batch selection only after all candidates fail. On this trial the alternate selection passed public validation and practice. A separate signed run passed fresh private acceptance and final draws. This revision used six total batches, 486 rows, 51 fits, 18 actions and 5.15 process CPU seconds. It is a targeted recovery check after inspecting the failure. The independent draws evaluate the frozen model on the same device. The revised selection does not establish performance on new equipment.

## Historical single-term validation

Before joint construction, the original six signed submissions passed both smoke and private cohorts. That rehearsal used the earlier integration method and lower-amplitude test profiles. The v1 artifacts require their original evaluation code. Avoid comparing error magnitudes across these versions.

## Failures exercised

- Duplicate loss coefficients produced sensitivity rank one. Missing spring feedback drove calibration to a bound. Omitting the drive lag reached structural triage.
- A clock error forced a return to mapping. Reassembly invalidated the previous candidate. The wrong correction could not freeze.
- A changed weight, an edited fit count and an unsigned timing change failed reconstruction or authentication. Reusing a bound evaluator key for a different batch failed.
- A deliberately altered state violated the energy balance. The physics mask preserved a nonzero forecast origin.
- Early exit and truncation removed public validation credit.

## Limits

The reference controller knows the two families, consults public port descriptions and tries alternatives. The library allows a small set of discrete choices. A policy could learn shortcuts on these two mathematically related systems. The results establish a solvable training interface and positive controls. They do not establish autonomous discovery on unseen machine types. Shifted conditions vary the drive and disturbance on the same device. External physical systems, arbitrary equation code and biological workflows are outside this implementation.

Only public demonstrations belong in policy training. Keep key files, signature records and private reports inside the evaluation boundary. The [decision log](decisions.tsv) records intermediate failures and fixes.
