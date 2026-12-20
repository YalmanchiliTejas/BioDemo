# How the agent builds a machine twin

Start at [the 16 example actions](../training/machine_demo.py). The example asks for one chamber model. Its two tasks share the same heat flow. Two separate regressions could each give a plausible temperature even if both gained the same heat. The coupled model checks the sign of the transfer in both balances.

The example uses a scripted teacher. Python runs the actual preprocessing, equation checks, fitting and independent evaluation. The teacher supplies the engineering decisions. During a model-driven run, the local checkpoint supplies each action instead. The same checks run in both cases.

## Reproduce the example

Run in a Python 3.11+ environment with the [calibration dependencies](../../../calibration/pyproject.toml). Use a new directory for each recorded demonstration. The commands below generate synthetic data only.

```sh
export PYTHONPATH=calibration/src
demo=$(mktemp -d)
python -m backend.Research.training.machine_demo "$demo"
python -m backend.Research.digital_twin_agent audit \
  --candidate "$demo/candidate.json" \
  --export "$demo/split/evaluator/final_test.json" \
  --output "$demo/audit.json"
```

Open `goal.json` for the equipment evidence. Open `plan.json` for the design that the teacher proposes. In `candidate.json`, follow `candidate.planner.actions`. Each entry pairs the submitted JSON with the Python observation. The last action names the chosen preview. Inspect `candidate.plan`, `candidate.fitted`, `candidate.diagnostics` and `candidate.selection` to compare the design with its results.

The example generates eight independent runs with a matrix exponential. The fitted model uses a numerical integrator. Five runs train the model. One lets the agent compare designs. Two stay sealed until the independent audit. The simulator was deliberately built with a correction that the learner can represent. Recovering it tests the software. Use separate real equipment data to estimate practical accuracy.

## 4.1 Define the machine and its tasks

See the [private structure key](STRUCTURE.md) for how to keep role labels out of the prompt and grade the four groups by subsystem after submission.

[The entry point](harness.py#L53) accepts `use="machine_twin"`, equipment ID, revision, catalog family, optional run kind and `equipment`. The equipment object contains the process description, authorized document excerpts keyed by source ID, channel descriptions and units, operating modes, and optional ratings, bounds, roles, component families and error tolerances. The goal takes no target channel. The caller chooses the trusted split. The agent proposes the decomposition.

| Step and file | Input | Result |
|---|---|---|
| [Offline preparation](data_preprocessing/pipeline.py) | Authorized exports, equipment revision and channel specification | Locked clean, evaluation, trash and review files. New clean files also carry a digest of the sealed normal replay data. |
| [get_training_validation_test_data](harness.py#L288) | Goal, manifest ID and clean file selected outside the model | Verified assignments and development readings in Python. The agent sees a summary. |
| [inspect_equipment](machine_actions.py) | Caller-supplied equipment evidence | Inventory and engineering excerpts available as data. No live retrieval or automatic document extraction. |
| [profile_signals](machine_data.py) | Training batches | Ranges, sampling intervals, gaps, missing and delayed readings, variation and observed mode counts. Missing counts use the union of recorded timestamps. Set a maximum gap to catch complete outages. |
| [define_machine](machine.py) | Proposed boundary, subsystems, connections and variables | A MachineSpec checked against the inventory. Source keys must exist and structured ratings must match. |
| [define_modeling_tasks](machine_graph.py) | One purpose and owner per task, dependencies, states and outputs | Every subsystem has work. Each state and output belongs to exactly one task. The graph later checks dependencies against actual equation reads. |

In the chamber, heater power is a control. Room temperature is a measured external disturbance. The fan tag chooses a mode. The internal state contains shelf and wall temperatures. The two probes are measured outputs. A hidden state can start at a documented value. The tool keeps unknown disturbances visible and rejects attempts to use them as if measured. Model parameters such as heat capacity are separate from the state.

The development reader checks source cells, timestamp availability, revision, units, quality, complete aligned grids and chronological whole batches. It rejects invalid inputs and leaves sorting and quarantine to offline preprocessing. A source key establishes traceability. A reviewer must still judge whether the excerpt supports the interpretation. The tools cannot discover equipment omitted from the supplied evidence.

## 4.2 Connect the equations

[The catalog](registry.py) exposes callable equations, units, assumptions and references. The optional `equipment.component_families` list makes other component catalogs available in the same graph. The agent can call `catalog` and `calculate` before using `propose_equations`. A proposed node names a law, arguments, task, evidence source, confidence category and rationale. It can also identify a gap, impose bounds or override the law in a recorded mode.

[Program](machine_graph.py) orders algebraic operations within each mode and rejects cycles, missing rates, incorrect units and measured outputs used as predictors. A state can influence another state and receive feedback through its derivative. In the example, both temperatures evolve simultaneously.

```text
transfer    = contact × (shelf_t − wall_t)
external    = fan_dependent_conductance × (ambient − wall_t)
shelf_rate  = (heater − transfer) / shelf_capacity
wall_rate   = (transfer + external) / wall_capacity
```

`check_physics` returns the knowledge grouped into laws, empirical relationships and hypotheses, plus the signed heat balances and unresolved gaps. The compiler checks direct thermal storage, shared exchange endpoints, sign and repeated power inputs. During replay it checks domains, bounds, heat-flow direction and equilibrium. These are specific checks for the implemented laws. The compiler supports explicit ordinary differential equations and acyclic algebraic calculations. It cannot solve arbitrary implicit systems, partial differential equations or code supplied by the agent.

## 4.3 Choose what to learn

[The design workspace](machine_actions.py) runs `identify_gaps` on training data. It reports gaps, input variation, the physics baseline, measured errors above tolerance and any baseline fitting problem. A discrepancy alone cannot establish which mechanism caused it.

The agent calls `propose_hybrid` for each uncertain term. It can retain a relationship with a reason. A serial correction changes a named input before computing the equation. A parallel correction adds to its result. Different nodes can use different strategies. Each learner names causal features, a unit, a rationale and an optional positive limit. For direct fitting the available bases are linear, additive quadratic and additive tanh. With a limit, the result is the limit times tanh of the fitted predictor. Without one, the predictor passes through directly. A nominal physics calculation must exist at zero correction.

The example adjusts the contact conductance by at most 1 W/K as heater power varies. The corrected value feeds one shared transfer term. The [pump test](tests/test_machine_agent.py) instead fits an additive power offset at the output. Both use the same machine tools.

[The solver](dynamics.py) takes the assembled plan and a series per batch. It normalizes features on training runs and fits free parameters and direct correction weights jointly. Loss scales use each output's tolerance, then training range, then one unit for a constant channel. Each run has equal weight. Inputs hold their left-endpoint values over each interval. A probe reading used for initialization is excluded from the error at that instant. Later measurements only score predictions. Algebraic outputs include their first sample. The solver checks numerical sensitivity rank for parameters and initial states. These checks are local to the training data.

## 4.4 and 4.5 Fit, compare and freeze

See the [training walkthrough and checklist](TRAINING.md). The agent can call `analyze_residuals` to inspect training discrepancies before proposing corrections. At preview the harness fits a physics baseline, checks any direct proposal and then evaluates indirect corrections on terminal outputs. Use `learner="auto"` for the gated Bayesian Ridge and Gaussian process comparison. Inspect `candidate.diagnostics.selection_policy` to see which proposals survived. The frozen plan contains the selected corrections.

## How ReAct reviews a design

1. [react.py](react.py) asks for one JSON action. [inkling.py](inkling.py) checks the configured local model and checkpoint and allows a larger response for machine graphs. A demonstration can supply actions directly with explicit teacher provenance.
2. [machine_actions.py](machine_actions.py) validates each proposal. Changing a proposal clears dependent work, even when the replacement fails. The agent sees what failed and can revise it. Previously successful numbered previews remain selectable.
3. `assemble_twin` checks the entire graph and returns a design digest. `preview` fits training runs, then reports validation errors by sensor and mode, baseline error, bias, mode coverage and sensitivity rank. The agent can compare architectures in any order.
4. `submit` requires a successful preview ID and a reason. [harness.py](harness.py#L435) freezes the chosen design, coefficients, evidence and action history together. The agent can also stop for engineering evidence. The default machine budget is 24 actions, with a maximum of 32.
5. [evaluation.py](data_preprocessing/evaluation.py) verifies the manifest and evidence before [audit](harness.py#L520) replays the untouched test runs. The CLI uses [__main__.py](__main__.py). Missing modes, missing limits or excessive overall or per-mode test error block a pass. A passing result still requires review. Keep the fault library separate.

## Training and the real model path

[The demonstration recorder](../training/machine_demo.py) writes one JSONL row per action. Each row has the exact prompt up to that point, the teacher completion, a synthetic source label and a manifest ID. The 16 rows form **one episode**. Keep episodes together when partitioning data. The recorder checks that the proposed improvement survives validation before writing the example. It never reads the evaluator file to choose the model.

To run a local policy, replace the teacher with the normal build command. Supply a served checkpoint and its commit. Use the manifest ID from the preparation process. The example goal is in the demo directory.

```sh
python -m backend.Research.digital_twin_agent build \
  --task "$demo/goal.json" --export "$demo/split/development/clean.json" \
  --manifest-id "$MANIFEST_ID" --revision "$MODEL_REVISION" \
  --output "$demo/policy-candidate.json"
```

For real use, mount only development data for the policy, keep the evaluator separate, and supply authorized evidence excerpts. File integrity checks do not enforce operating-system permissions. The existing [agent training command](../training/train.py) prints a plan. It does not update policy weights. The demo trains the numerical twin only.

See the [implementation checklist and adversarial review](MACHINE_CHECKLIST.md).
