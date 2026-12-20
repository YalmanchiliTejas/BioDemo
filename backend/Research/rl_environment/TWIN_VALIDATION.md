# Equipment curriculum validation on 16 December 2026

The question is whether an agent can construct a coupled equipment model from limited observations, show which learned corrections matter, and use the model to investigate deviations. This run checks the grading and training interfaces with synthetic equipment and local policies. It cannot establish the performance of a trained engineering agent.

## Reproduce the public checks

Run from the repository root with the calibration test dependencies installed. The [curriculum guide](TWIN_CURRICULUM.md) describes setup, private evaluation and the JSON action contract.

```sh
python -m pytest -q -p no:cacheprovider backend/Research/rl_environment/tests calibration/tests --tb=short
python -m backend.Research.rl_environment.twin.curriculum smoke --seeds 31 53 --output-dir /tmp/twin-smoke
python -m backend.Research.rl_environment.examples.train_curriculum_smoke
```

The research and calibration suites passed all 75 tests. All eight thermal trials and 32 water-circuit trials completed without construction or integrity errors. All 32 water-circuit trials authenticated and replayed. Both water-circuit cohorts passed the integrity checks in all 64 evaluations. Quality is a separate decision.

| Level | Trials | Passed acceptance | Passed final | Interpretation |
|---|---:|---:|---:|---|
| 1 | 8 | 5 | Separate legacy report | Two seeds each for persistence, physics, ML and automated hybrid. Both thermal hybrids passed acceptance. |
| 2 | 8 | 2 | 2 | Physics and hybrid passed on seed 31. |
| 3 | 8 | 1 | 1 | The seed 53 hybrid passed. The seed 31 hybrid met fidelity limits but failed the temperature correction test. |
| 4 | 8 | 2 | 1 | Both hybrids passed acceptance. Only seed 53 passed the independent final cohort. |
| 5 | 8 | 0 | 0 | Both hybrids failed fault-window fidelity and decision requirements. |

At Levels 3–5 no physics-only, ML-only or persistence control passed either cohort. All six hybrid trials had ablation results on both cohorts. The 0.005 normalized error margin is a benchmark setting. Two public seeds cannot establish a generalization rate. Preserve failed trials in analyses.

The Level 5 reports contain six fault categories. Both hybrids missed thermal consistency under faults and failed to beat the zero-probability Brier baseline in at least one subsystem. Thermal investigation requirements failed in three of the four hybrid evaluations. Seed 53 met those requirements on the final cohort. Supplying exact simulator trajectories to the fidelity evaluator passed all eight combinations of Levels 2–5 and seeds 31 and 53. This positive control checks the physical rubric only. It does not show that the available model family can solve Level 5. Its default state initialization uses the last available sensor readings, which can themselves be biased.

### Efficiency evidence

The automated hybrid trials recorded zero human interventions. Levels 2 and 3 consumed six fitting runs and two validation runs per trial. Levels 4 and 5 consumed two fitting runs and one validation run. The latter used 182–190 historian rows per trial. Wall and process CPU time were recorded separately. No compute price was assumed. Local tests and evaluation overlapped, so elapsed times are diagnostic and unsuitable for a speed comparison.

A separate CLI check signed one reference hybrid per water-circuit level with a disposable runner key and graded them with an independent evaluator key. Four artifacts replayed, each from eight actions. Levels 2 and 4 passed acceptance, and Level 2 passed the final cohort. A changed signed subset and a CPU-time edit were both rejected before another report was produced. The CLI diagnostics are saved in `private-check/rejections.log`. This single-machine check tests the protocol. Deployment still needs separate access to runner credentials, holdout material and reports.

### Public training rehearsal

The [example](examples/train_curriculum_smoke.py) updates mean episode returns for three strategies on 12 public Level 3 tasks. It uses the undiscounted sum of action rewards. Each strategy is tried three times before greedy selection on three new seeds. The final three selections used inlet and outlet corrections and passed practice on seeds 1010–1012. The example checks that a learner can update from public feedback. It trains no language-model weights and makes no policy comparison on private data.

## Adversarial review

Three reviewers ran read-only checks on separate snapshots. Five reports reproduced independently. Two had the same history-limit cause, leaving four distinct fixes. Each reviewer had zero dropped findings. The exact commands below ran from the respective candidate directories under `/private/tmp/twin-interrogate-9bc78k7q`. Regressions in the repository preserve the checks after temporary files expire.

| Reviewer | Probe | Observed before the fix | Required and verified after the fix |
|---|---|---|---|
| GPT-6.3 Astra, candidate 1 | `probe_history.py` | Ordinary, detection and intervention exposed 8, 65 and 29 observed rows. | All three exposed at most 8 rows. |
| GPT-6.2 Sol, candidate 2 | `recheck_history.py` | Both matched branches received 28 rows. | Both received 8. |
| GPT-6.3 Astra, candidate 1 | `probe_usage.py` | One metered prompt in three calls appeared as a complete total with n = 1 and mean 112. | The subtotal and coverage remain visible, with n = 0 and no mean for complete totals. |
| GPT-6.2 Sol, candidate 2 | `recheck_conservation.py` | A 1.5 L jump passed with zero integrated violations. | The 0.40 L balance gate failed, with 27 of 72 integrated windows in violation. |
| GPT-6.1 Terra, candidate 3 | `probe_sequential.py` | Only the alert at 31 seconds opened an investigation. | Both alerts opened investigations at 31 and 336 seconds. |

```sh
# candidate-1
PYTHONPATH=.:calibration/src /private/tmp/biodemo-calibration-venv/bin/python probe_history.py
PYTHONPATH=.:calibration/src /private/tmp/biodemo-calibration-venv/bin/python probe_usage.py
# candidate-2
PYTHONPATH=.:calibration/src /private/tmp/biodemo-calibration-venv/bin/python recheck_history.py
PYTHONPATH=.:calibration/src /private/tmp/biodemo-calibration-venv/bin/python recheck_conservation.py
# candidate-3
PYTHONPATH=.:calibration/src /private/tmp/biodemo-calibration-venv/bin/python probe_sequential.py
```

The reruns used the working tree on the Python path with `-P` to avoid importing snapshot code. The local evidence directory is `/private/tmp/twin-validation-HQ6g4Jp6`. Public logs are `full-tests.log`, `oracle.log`, `training.jsonl` and `smoke/`. Keep the temporary runner and evaluator key files private. Do not reuse them in research runs.

## Decisions and limits

- **Foundational Thinking** kept physical variables, units, observation noise and uncertainty limits in the schema. Level 1 retains its existing interface.
- **Boundary Discipline** separated the public construction process, signed measurements and evaluator-owned outcomes.
- **Fix Root Causes** put the history limit in one function used by every prediction path.
- **Test Behavior Not Implementation** used edited artifacts, delayed evidence, physical jumps and incomplete metering as regression cases.
- **Sequence Work into Verifiable Units** separated provenance, ablation, reward, trajectory and investigation checks before the full evaluation.
- **Prove It Works** required successful reruns of each review probe and the independent CLI checks.
- **Explain the Number** kept trial counts, seed counts and comparison controls explicit, with separate acceptance and final results.
