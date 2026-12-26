# Digital twin agent

For a hosted model, follow the [Mistral pilot](HOSTED.md). It uses flat SSA actions by default and also supports optimized JSON.

Local Inkling builds use the original ReAct loop by default. Each turn adds one tool action and
its observation to the history. Open the [editable ReAct diagram](ReAct.drawio) in
diagrams.net for the loop and the 17 machine tools. The CLI accepts `--runner legacy`
to select ReAct explicitly or `--runner workspace` to try [compiled workspaces](../training/WORKSPACE.md).

Use `--runner optimized` to load the prepared split before the first call, propose a complete physics draft, patch it by ID and compare up to four previews at once. See `backend/Research/training/OPTIMIZED_REACT.md` for decoding options, benchmark results.

For equipment with several connected modeling tasks, start with the [machine walkthrough](MACHINE.md) and [section 4.1 to 4.3 checklist](MACHINE_CHECKLIST.md). See the [training and validation checklist](TRAINING.md) for sections 4.4 and 4.5, the residual learners and a runnable example. The `machine_twin` path shares one state trajectory across outputs and uses the existing offline split.

Use the [registry](registry.py) to look up engineering equations by equipment name. The harness can replay an individual equation on aligned measurements. The [equipment extension](EQUIPMENT.md) adds pipe, pump, valve, heat exchanger and compressor calculations from the supplied JSON. Its separate shelf solver fits a dynamic thermal model and a learned correction for empty chambers or inert loads. Both paths use historical inputs, so replay error cannot establish advance forecasting accuracy.

## Inspect the agent input

[registry.py](registry.py) defines `get_textbook_equations(name)`. For single replay tasks, [react.py](react.py) includes the matching rows in the first model prompt. Machine tasks request the executable catalog on demand. [harness.py](harness.py) owns the task, preview, freeze and audit steps. [inkling.py](inkling.py) sends each action request to the local model server.

```sh
python -m backend.Research.digital_twin_agent textbook pump
```

The command prints the same rows that the loop requests for this family. The lookup accepts model IDs, equipment labels and explicit aliases. It preserves the source order within each model. It does not guess related equations from a fuzzy name match. A legacy family without a textbook match returns an empty list and retains its existing tools.

The lookup reads `~/Downloads/Sievance_Biomanufacturing_Equation_Library.json` and checks its hash and content against the bundled index. It reports `origin=source_json`. A changed source raises an error. If the default file is absent, rows come from the bundled snapshot and report `origin=bundled_index`. Pass an explicit file path as `source=` to require that file.

[reference.py](reference.py) selects the fields exposed to the agent. The five supported mechanical equipment groups include expressions and conditions. The other 124 records expose metadata only. The [coverage table](EQUIPMENT.md) explains the distinction. The agent can call only the output IDs registered for its family.

## Look up equations

```python
from backend.Research.digital_twin_agent.registry import equations_for

equations = equations_for(name="tablet press")
print(list(equations))  # ['heckel', 'kawakita']
```

Each value is an [Equation](../rl_environment/equation_library.py) object. Use its `.measured(values, units)` method to check named scalar inputs. The JSON catalog includes expressions, units, bounds, assumptions and sources. `reference_only` lists topics without a callable in this dictionary. See the [catalog scope](../rl_environment/discovery/EQUATIONS.md) for the original family limits. The new inventory maps the imported source IDs to callable outputs. An empty list means the record is indexed only.

```sh
python -m backend.Research.digital_twin_agent inventory
python -m backend.Research.digital_twin_agent catalog pump
python -m backend.Research.digital_twin_agent catalog "tablet press"
```

## Check the workflow locally

Run these commands from the repository root in a Python 3.11 or newer virtual environment.

```sh
python -m pip install -e './calibration[test]' -r backend/Research/digital_twin_agent/requirements.txt
python -m pytest -q backend/Research/digital_twin_agent/tests calibration/tests backend/Research/rl_environment/tests/test_equation_library.py
```

The [shelf tests](tests/test_harness.py) run build and audit. The [ReAct tests](tests/test_react.py) exercise a simulated Inkling server and a nonthermal replay. No checkpoint or network service is needed for these tests.

## Reuse an offline split

Run [data preprocessing](data_preprocessing/README.md) independently when a new snapshot is available. Keep the printed manifest ID. Give the modelling process read-only access to `development/clean.json` alone. Reuse the same file and ID to regenerate a twin against the same data.

Make `goal.json` from a task example below by omitting `train`, `selection`, `reserved`, and `suspected_faults`. For shelf replay, include the same `run_kind` in the preprocessing spec and goal.

```sh
python -m backend.Research.digital_twin_agent build --task goal.json \
  --export development/clean.json --manifest-id "$MANIFEST_ID" \
  --revision "$MODEL_REVISION" --output candidate.json
```

The first ReAct action is `{"tool":"get_training_validation_test_data"}`. The harness verifies the file against the supplied ID. It keeps the readings in Python and shows the model the task, training channels, units, development counts, and screen status. The model cannot select paths or change the split. A single replay can complete in three actions including preview and submit. Machine tasks define and assemble a design before preview. Use `--plan plan.json` in place of `--revision` to build with a reviewed plan and the same checks.

On the separate evaluator, run the following command for normal replay. The [fault evaluator](data_preprocessing/evaluation.py) also requires a frozen detector.

```sh
python -m backend.Research.digital_twin_agent audit --candidate candidate.json \
  --export evaluator/final_test.json --output report.json
```

## Build with manually assigned runs

1. Export two complete, ready `sievance.simulation_dataset.v1` files from your approved onboarding system. Keep development and reserved runs in separate files. Give only the evaluator access to the reserved file.
2. Save the engineering request as `task.json`. Replace the example IDs, equipment revision, run kind, decision and error limit. Record any suspected faults separately from all three splits.
3. For a run without a model server, save a reviewed mapping as `plan.json`. Use the exact channel keys in the export.

Example shelf task

```json
{
  "equipment_id": "SYN-SHELF-1", "equipment_revision": "test-r1",
  "run_kind": "empty_chamber", "decision": "Assess historical replay error",
  "use": "shelf_temperature_replay", "horizon": "whole_batch",
  "max_mean_batch_rmse_k": 2.0,
  "train": ["B0", "B1", "B2"], "selection": ["B3", "B4"],
  "reserved": ["B5"], "suspected_faults": ["B6"]
}
```

Example shelf plan

```json
{
  "shelf_channel": "shelf", "fluid_channel": "fluid", "ambient_channel": "room",
  "equations": ["conductance", "thermal_storage"],
  "design": {
    "architecture": "serial", "target": "fluid_coupling",
    "feature": "fluid_drive", "learner": "linear",
    "correction": "bounded", "limit": 0.025, "unit": "1/min",
    "rationale": "Test a small coupling change while preserving zero heat flow at equilibrium."
  }
}
```

For a single catalog equation with all arguments measured, use this alternative task and plan. For fixed equipment parameters, use [equipment replay](EQUIPMENT.md). The test fixture uses synthetic channels. Each input, including any coefficient, must be available as a distinct channel with the exact catalog unit. Each run needs at least four aligned timestamps. The target is held apart from the inputs. This path evaluates the supplied coefficients directly and reports mean batch RMSE in the output unit. It does not estimate coefficients or assemble a full equipment simulator.

```json
{
  "use": "equation_replay", "family": "tablet press", "target": "density",
  "output_unit": "fraction", "max_mean_batch_rmse": 0.01,
  "equipment_id": "SYN-1", "equipment_revision": "r1",
  "decision": "Check synthetic density replay", "horizon": "whole_batch",
  "train": ["run1"], "selection": ["run2"], "reserved": ["run3"], "suspected_faults": []
}
```

```json
{
  "equation": "heckel", "inputs": {"P": "pressure", "K": "slope", "A": "intercept"},
  "design": {"architecture": "physics", "correction": "none", "rationale": "Check the uncorrected catalog equation."}
}
```

Run with a supplied plan.

```sh
agent=backend.Research.digital_twin_agent
python -m "$agent" build --task task.json --export development.json --plan plan.json --output candidate.json
```

To have Inkling propose the plan, start your local completion server separately. Set `MODEL_REVISION` to the exact 40-character checkpoint commit. Use a new output path for each build.

```sh
python -m backend.Research.digital_twin_agent build --task task.json --export development.json \
  --revision "${MODEL_REVISION:?}" --port 30000 --output inkling-candidate.json
```

The adapter follows the [existing research checkpoint convention](../rl_environment/tml_sglang.py) and defaults to `thinkingmachines/TML-d24-varloop-research`. Use `--model` to specify the ID your Inkling 2 Mini Base server reports. The adapter checks `/server_info` before each JSON action request from `/v1/completions` over loopback. The response must include completion token usage. Only pass `--depth` when the server supplies the repository's per-generation execution counters.

## How Inkling uses ReAct

The model receives task metadata, training ranges, channels, and units. Fixed equipment parameters remain private except for their names and units. Each action produces an observation for the next turn. The agent can inspect the family with `catalog`, check a scalar with `calculate`, and propose a complete design with `preview`. Only the evaluator receives held-out readings.

## Design and compare candidates

The prepared-split agent requires a `design` in every preview. Give a short `rationale` for each proposal. The physics-only example above establishes a baseline. These choices change the actual fitted equation.

| Choice | Shelf temperature | Catalog equations |
|---|---|---|
| Physics | Conductance from the fluid. Choose linear room exchange or replace it with [radiative exchange](https://openstax.org/books/university-physics-volume-2/pages/1-6-mechanisms-of-heat-transfer). Both use thermal storage. | Select one registered equation matching the requested output unit. |
| Serial | Learn a change to `fluid_coupling` or `ambient_coupling` in `1/min` before computing the rate. Each coupling must stay inside its physical bounds. | Change one measured input named by `target` in its catalog unit. Fixed ratings cannot be targets. |
| Parallel | Add a learned rate in `K/min` before integrating the trajectory. | Add a learned correction in output units. Equipment tasks require a bounded correction within `max_offset`. |

For fourth-power room exchange, use `["conductance","radiative_exchange","thermal_storage"]`. Its room driving term is the difference of fourth powers divided by `4 * 300³` to express the coefficient as a slope at 300 K. The room sensor must represent the effective surroundings for this assumption to hold.

Choose one feature. Shelf models use `fluid_drive` or `ambient_drive`. Catalog models use a measured argument name. Choose a `linear` or `quadratic` function with an intercept on the standardized training feature. A bounded design fits through `limit * tanh(value)`. An unbounded design omits `limit` and uses the fitted value directly. The harness fits the base physics first and then estimates the correction on training data only. Each batch contributes equal total weight to the correction loss. The bounds below are synthetic examples.

Example second preview after the serial design above

```json
{
  "tool": "preview",
  "plan": {
    "shelf_channel": "shelf", "fluid_channel": "fluid", "ambient_channel": "room",
    "equations": ["conductance", "thermal_storage"],
    "design": {
      "architecture": "parallel", "feature": "fluid_drive", "learner": "quadratic",
      "correction": "bounded", "limit": 0.5, "unit": "K/min",
      "rationale": "Check whether a nonlinear residual explains the remaining heat rate."
    }
  }
}
```

Each successful preview returns a `preview_id`. The agent can select an earlier fit without refitting it.

```json
{"tool":"submit","preview_id":1,"reason":"Prefer the serial correction because it preserves thermal equilibrium."}
```

A bare `submit` uses the latest successful preview. A failed preview clears that shortcut. Earlier successful previews remain available by ID. `stop` or exhaustion of the default ten actions leaves no submission.

Compare training and validation errors, signed bias, worst-run error, correction magnitude, and extrapolation. Shelf previews also report the base parameter rank, conditioning, the predicted rate at three equal temperatures of 300 K, and the largest local rate derivative with respect to shelf temperature along validation trajectories. A positive derivative suggests local amplification. These checks cannot prove stability or establish a physical cause. A proposal can have lower error and still warrant rejection. See the [scripted design comparison](tests/test_model_design.py).

Legacy supplied shelf plans without a design retain the earlier automatic comparison. Manually assigned equation tasks without a design retain their original replay behavior. New agent proposals on prepared data always use the explicit design.

Review `candidate.planner.actions` for the trace. Inspect the proposed roles before relying on results. Units alone cannot distinguish two temperature probes. The model cannot call the independent audit. A supplied `--plan` bypasses the model loop.

## Audit a frozen version

Keep the candidate ID with the independent evaluator. The fingerprint detects accidental edits. It does not authenticate the author.

```sh
python -m backend.Research.digital_twin_agent audit --candidate candidate.json \
  --export reserved.json --output audit.json
```

For shelf replay, add `--previous prior.json` to compare compatible versions on the same later runs. A positive `shadow.change_k` means the new model's error increased. This offline comparison cannot establish live shadow performance.

Verify the `reviewer_checks` fields against equipment and batch records. The agent rejects conflicting segment metadata. When the source omits the revision or run kind, these values remain operator assertions. Matching the export count catches previews but cannot establish that the historian captured an entire run.

## How the shelf solver implements page two

| Page 2 stage | Behavior and limits |
| --- | --- |
| Define the task | Lock equipment, revision, use, whole-run horizon, mean batch RMSE limit and distinct batch IDs. |
| Map the evidence | Preserve source references through [prepare](../../../calibration/src/sievance_calibration/onboarding.py). Reject shared cells, invalid units, gaps in alignment and flagged or late readings when supplied. Missing availability metadata remains unknown. |
| Select feasible equations | Check the selected heat paths against the [equation library](../rl_environment/equation_library.py). Compare their combined rate to the fitted solver. Block rank deficiency or a parameter at a bound. |
| Fit and challenge | Score the proposed design and the physics baseline. The agent chooses a preview and the harness records its plan and fitted state. |
| Audit | Check the frozen artifact on later runs. Reject reused batches, identical histories and overlapping source cells. Error above the locked limit yields `blocked`. |
| Review and shadow | A passing error check yields `review_required`. Predictive uncertainty, shifts, missing readings, fault visibility and false alerts remain open. No approval, registry write, deployment or automatic refit occurs. |

The [decision log](decisions.tsv) records choices and checks. The calibration engine fits the equipment model independently.
