# Training and validating a machine twin

This covers sections 4.4 and 4.5 for the [coupled machine](MACHINE.md). The agent chooses where to put a correction and why. Python fits the proposed design and can keep simpler equations. The language model's weights stay fixed.

## Follow one reading

Suppose the physics predicts 40 W and the meter reads 42 W. The training target for a **meter correction** is +2 W. The model must predict that difference from information available during replay. It cannot use the measured answer as a feature. If the discrepancy instead comes from how heat flows between two bodies, changing the displayed meter reading would leave both temperatures wrong. A **direct correction** to their shared conductance changes the flow in both balances during simulation.

| Open in order | What goes in and what comes out |
|---|---|
| [Offline spec](data_preprocessing/README.md#optional-development-fault-checks) and [pipeline](data_preprocessing/pipeline.py) | A trusted operator chooses any development faults before splitting. The harness reads only the locked development export. |
| [ReAct](react.py) and [machine actions](machine_actions.py) | After proposing equations, call `analyze_residuals`. Read the training profile. Reconsider missing terms, units, timing and sensor quality. Revise the equations or justify a correction with `propose_hybrid`. Then assemble and preview. |
| [Machine](machine.py) and [graph](machine_graph.py) | Check the correction's location, unit, features and optional limit. An indirect prediction can change a terminal observation only. |
| [Harness](harness.py#L435) | Check evidence, disjoint batches and chronology. Supply training, validation, any fault challenges and output scales to [train_and_select](model_selection.py). |
| [Dynamics](dynamics.py) | Fit physics, then jointly fit free physical parameters and any direct corrections by constrained nonlinear least squares. Squared errors are scaled by tolerance or training range, with equal weight per run. |
| [Residual analysis](residual_analysis.py) and [learners](residuals.py) | Subtract the accepted simulation from the measurements at scoring times. Fit one indirect model per proposed output using training data. Compare eligible models on later validation batches. |
| [Selection](model_selection.py) and [evaluation](data_preprocessing/evaluation.py) | Read `candidate.diagnostics.selection_policy` for the baseline, attempted learners, rejections, bounds, uncertainty and review flags. Submit a successful preview with a reason. Replay the frozen bundle on the evaluator. |

### Choose the route

* **Direct** uses `linear`, `quadratic` or `tanh` in serial or parallel positions. A declared limit uses smooth tanh saturation. These coefficients come from trajectory fitting. Their posterior uncertainty is unavailable.
* **Indirect** uses `parallel` on a terminal output. Set `learner` to `bayesian_ridge` to compare linear, additive quadratic and fixed tanh features. Set it to `auto` or `gp` to allow a Gaussian process after that comparison. Neither forces escalation. The GP compares Matérn 3/2 and RBF with fixed unit length on standardized features and a zero residual prior. Far from support its mean correction approaches zero.
* Both indirect families implement `ResidualModel.fit`, `predict_with_uncertainty` and `serialize_bounds`. The mean is clipped if a limit is supplied. The standard deviation concerns the latent correction before clipping. Sensor noise, model assumptions and physical parameter uncertainty require separate assessment.

## Implementation checklist · 16/16

These checks describe the software and synthetic tests. The numerical cutoffs are initial engineering choices. Reassess them on representative equipment before operational use.

### 4.4 Training

- [x] Keep the offline split and lock complete fault events separately. [Split tests](tests/test_challenge_split.py)
- [x] Fit the physical baseline first and record the source, gap, assumptions and justification for proposed corrections. [Selection](model_selection.py)
- [x] Expose training-only residual quantiles, variance, lag-one correlation, feature relationships, rank and modes. [Agent test](tests/test_model_selection.py)
- [x] Fit bounded direct corrections inside the simulation with at least five training batches. Check parameter sensitivity and initial-state observability. [Solver](dynamics.py)
- [x] Score the first reading unless that output initialized a state. Prevent indirect corrections feeding back into any equation or derivative. [State tests](tests/test_model_selection.py)
- [x] Fit three Bayesian Ridge bases with equal total batch weight and training-only scaling. [Estimator tests](tests/test_residuals.py)
- [x] Fit two GP kernels with deterministic support balanced across batches, capped at 384 rows for predictable cost. [GP tests](tests/test_residuals.py)
- [x] Freeze numeric parameters, feature scaling, bounds and posterior factors. Test predictions and uncertainty after JSON reload. [Round-trip tests](tests/test_residuals.py)

### 4.5 Validation

- [x] Require at least five training and three validation batches for indirect fits, full feature rank, distinct inputs, matching modes and at least 80% supported samples per validation batch. [Data gates](tests/test_model_selection.py)
- [x] Stop at physics or Ridge when appropriate. GP requires 15–384 training batches, at least max(12, 3 × feature count) distinct inputs, an unmet tolerance and a development fault challenge. [Policy](model_selection.py)
- [x] Before fitting a GP, require a training-derived residual pattern to reduce squared error by over 20% on supported points in at least three and at least 75% of validation batches. [Pattern check](residual_analysis.py)
- [x] Require at least 10% lower mean batch RMSE and wins on at least 75% of batches. Direct comparisons aggregate scaled outputs. Indirect comparisons use the individual output. Reject regressions in operating-mode scores. [Comparison](model_selection.py)
- [x] Check physical bounds during replay and guard previously visible fault discrepancies by batch, mode and output. Require GP healthy validation batch and mode scores within tolerance. [Challenge tests](tests/test_model_selection.py)
- [x] Keep usable physics when optional corrections fail selection. Flag limited direct validation, missing fault evidence for selected corrections and unknown disturbances. [Fallback tests](tests/test_model_selection.py)
- [x] Keep high-capacity models disabled and reject attempts to insert indirect learners in serial paths. [Contract tests](tests/test_model_selection.py)
- [x] Change sealed values and verify unchanged fits and validation. Reload a frozen agent candidate with fitting disabled and run separate normal and fault audits. [End-to-end test](tests/test_model_selection.py)

## Reproduce the examples

Use the environment in the [local setup](README.md#check-the-workflow-locally) from the repository root. The [synthetic meter](indirect_example.py) supplies a reviewed plan. The [chamber demo](MACHINE.md#reproduce-the-example) exercises the direct route with a scripted agent.

```sh
export PYTHONPATH=calibration/src
demo=$(mktemp -d)
package=backend.Research.digital_twin_agent
manifest=$(python -m "$package.indirect_example" "$demo")
python -m "$package" build --task "$demo/goal.json" --plan "$demo/plan.json" \
  --export "$demo/split/development/clean.json" --manifest-id "$manifest" --output "$demo/candidate.json"
python -m "$package" audit --candidate "$demo/candidate.json" \
  --export "$demo/split/evaluator/final_test.json" --output "$demo/audit.json"
python -m pytest -q backend/Research/digital_twin_agent/tests calibration/tests backend/Research/rl_environment/tests/test_equation_library.py
```

The CLI audit measures normal replay. The end-to-end test also invokes the separate fault evaluator with a fixed whole-run meter RMSE threshold of 0.25 W. The meter has 20 training batches, four validation batches, one development fault, six sealed normal batches and one sealed fault.

| Meter model | Validation RMSE in W | Decision |
|---|---:|---|
| Physics | 1.4515 | Baseline |
| Best Ridge, quadratic | 1.4497 | Gain below 10% |
| RBF GP | 0.3769 | Above tolerance |
| Matérn GP | 0.0188 | Selected, improved all four batches |

Sealed normal RMSE was 0.01885 W compared with 1.45150 W for physics. The detector caught one of one sealed faults with zero alarms on six normal runs. Both demos returned `review_required`. The direct demo has one validation batch and no development fault challenge. Its result is preliminary.

## Interrogate review

The intent was to improve repeatable errors while preserving physical validity, fault visibility and a usable baseline. Three independent reviewers exercised isolated copies of the original implementation. All four distinct findings reproduced. Repairs are covered by the [selection regressions](tests/test_model_selection.py).

| Reviewers and original probes | Original observed failure | Current behavior |
|---|---|---|
| train and policy, each using `repro.py` | Direct candidate gained 78.57% in one probe and 18.18% in another while worsening three of four batches. | Reject one win in four. |
| train and policy, same probes | Removing a learner raised `Symbols cannot affect any output: ['load']`. | Keep physics and report the unused input. |
| evidence, `repro.py` | Selected a 100.98 W prediction with a 100 W limit. | Reject the correction during full challenge replay. |
| evidence, `repro_modes.py` | High-mode error fell from 1.379 W to almost zero while low-mode error rose from zero to 0.605 W. Overall error stayed above 0.25 W and hid the loss of a fault signal. | Veto masking in each mode. |

The original snapshot commands were `PYTHONPATH=.:calibration/src python repro.py` in each review copy and `PYTHONPATH=.:calibration/src python repro_modes.py` in the evidence copy. Zero findings were dropped for train, policy or evidence. Duplicate reproductions are grouped above. Run the permanent cases with the following command.

```sh
python -m pytest -q backend/Research/digital_twin_agent/tests/test_model_selection.py \
  -k 'unneeded_feature or challenge_must or agent_runs'
```

The repeatability check looks at binned single features and can miss interactions. A threshold crossing is a proxy for fault visibility. Repeated preview selection can overfit validation, so keep final evidence independent. The agent is prompted to reconsider missing physics. The checks cannot prove completeness of the equations or accuracy on real data.
