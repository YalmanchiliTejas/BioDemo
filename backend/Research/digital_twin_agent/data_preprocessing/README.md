# Prepare historical equipment runs

Run the tool once on an authorized snapshot before the modelling agent starts. It reads local exports and writes a new directory. It never connects to a plant system. The [synthetic pump example](../tests/test_data_preprocessing.py) includes continuous readings without batch IDs, a task specification, and a full build and audit.

## Prepare the four files

Install the [agent's calibration dependencies](../README.md#check-the-workflow-locally). Run this command from the repository root in the trusted preparation process.

```sh
python -m backend.Research.digital_twin_agent.data_preprocessing \
  --asset bench --spec spec.json --evidence snapshot.json --output split-001
```

Keep the printed manifest ID in the evaluator's records. The tool hashes the input, settings, and four outputs. A retry verifies the existing package. Changed inputs require a new output directory and a new evaluation decision. The manifest detects edits against a trusted ID. It cannot authenticate the author or prevent people with access to the raw data from making another split.

| File | Contents |
|---|---|
| `development/clean.json` | Training and validation readings, split IDs, source references, the screening result and any preregistered development challenges |
| `evaluator/final_test.json` | The newest clean runs under `sealed_eval`, remaining confirmed equipment faults under `fault_library`, and their adjudication records |
| `restricted/trash.json` | Rejected records under `invalid`. Older equipment data stays intact under `prior_revision` |
| `restricted/engineer_review.json` | Ambiguous cases and reasons in `queue`. Separate supporting records link development runs to the original evidence |

**Expose only `development/clean.json` to the modelling process.** Use a separate account or container with that file mounted read-only. Keep the source snapshot, evaluator file, and restricted files outside its mounts. Owner-only permissions cannot isolate two processes running as the same user. Bind the asset, snapshot, spec, and destination in a trusted caller. Never let the model choose filesystem paths or rerun preparation with different settings.

## Optional development fault checks

By default all confirmed, trustworthy faults stay sealed. For a **new** split, the trusted preparer can include `"development_fault_ids": ["development-event"]` in the spec. Each ID identifies a whole confirmed QMS event. The preparer must choose it before locking the split. Every selected run must precede the sealed normal period. At least one separate confirmed event must stay sealed.

Those readings appear in the separate `fault_challenge` object in the development file. The Python selector uses them to reject corrections that hide a known discrepancy. The model prompt receives summary diagnostics. Neither training nor normal validation includes those readings. The modelling process can read the development challenges, so treat them as development evidence. Without them, the [training policy](../TRAINING.md) disables GP escalation and flags other selected corrections for review.

## Supply evidence

Use one site and evidence scope per snapshot. The top-level JSON object contains these fields.

| Field | Record format |
|---|---|
| `historian` | A complete, ready `sievance.simulation_dataset.v1` export or a raw `sievance.historian_snapshot.v1` object. Include `schema`, `synthetic`, `site_id`, `evidence_scope`, `counts.observations`, `sources`, and `observations`. Each source has `document_id` and `sha256`. |
| `mes` | Verified windows with `start` and `end_exclusive`, optional `phases` with the same time fields, and any abort or manual status. |
| `qms` | One adjudication per run. Use `status: released` or `status: confirmed_fault` with a `fault_id`. Unresolved deviations and aborts need review. |
| `cmms` | One calibration disposition per run with `equipment_revision` and `calibration: pass` or `fail`. |
| `lims` | Optional assays with `sample_time`. The tool checks the sample time against the window and keeps the assay with the evidence. |
| `overhauls` | Optional maintenance events with `equipment_id`, `timestamp`, and `source`. |

Give each MES, QMS, CMMS, and LIMS record an `equipment_id`, `batch_id`, and `source` reference. Use ISO timestamps with UTC offsets. If a reading lacks an ID, the tool uses its verified MES window. It queues unassigned readings and ambiguous windows for an engineer. It never infers release status or a confirmed fault from a sensor excursion.

Each historian observation needs `equipment_id`, `timestamp`, `channel`, `value`, `unit`, and a nonempty `source` array of document IDs, line numbers, and columns. Map OPC status to `quality` before import. Use `good`, `bad`, `dead`, or `invalid`. Missing or uncertain quality requires review. Include `mode`, `saturated`, `clock_skew`, `corrupt`, and `available_at` when recorded. The tool compares exact UTC timestamps. It rejects duplicates, late readings, missing aligned channels, and fewer than four time points. It cannot prove complete historian coverage without sampling information.

## Configure checks

This synthetic pump specification illustrates the file shape. Set limits and tolerance using reviewed equipment evidence.

```json
{
  "equipment_revision": "v1",
  "channels": {
    "flow": {"unit": "m^3/s", "flatline_samples": 4},
    "rise": {"unit": "Pa"},
    "shaft": {"unit": "W", "limits": [0, 1000]}
  },
  "screen": {
    "family": "pump", "equation": "pump.power.P_shaft",
    "inputs": {"Q": "flow", "DeltaP": "rise"}, "target": "shaft",
    "parameters": {"eta": {"value": 0.8, "unit": "1", "source": "synthetic-rating"}},
    "tolerance": 0.5
  }
}
```

Only configured channels enter replay. Check [the conversion table](evidence.py) for supported unit pairs. Set `flatline_samples` only on signals expected to vary. A constant setpoint can be valid. Set `limits` to flag saturation and `max_gap_seconds` at the top level to reject missing intervals. Set `revision_jump` only on a known revision indicator. This optional heuristic archives earlier runs when two consecutive batch medians differ from both preceding medians by at least the threshold in one direction. Check archived runs against maintenance records.

The tool rounds the 65% and 80% chronological boundaries to whole runs. It keeps at least one run per group and halts below three clean runs. Confirmed faults never participate in this split. The fault set can include older events. It tests historical fault recognition separately from later-run replay.

Omit `screen` for partitioning alone. The receipt reports `not_requested`. With screening enabled, preparation uses only the locked training group. Scalar equations fit a Huber offset in output units. The [shelf example](../tests/test_data_preprocessing.py) uses `lyophilizer-shelf-thermal.v1` and fits two bounded couplings with Huber loss. Both paths check batch errors and drift. The screen requires four training batches. A common residual offset suggests hybrid modelling. Strong drift, consecutive outliers, more than two outliers, or more than 15% flagged halt the split. Isolated outliers move to review. The tool checks the remaining training group once without promoting later runs. These are screening heuristics, not validated diagnostic thresholds.

## Use the existing harness

The trusted caller runs `prepare_splits(asset_id, spec, evidence=snapshot, output=path)`. Pass only the resulting ID and the development file to the modelling process.

```python
from backend.Research.digital_twin_agent.harness import run_agent_from_split

bundle = run_agent_from_split(replay_request, manifest_id=manifest_id,
                              clean_file=clean_path, planner=planner)
```

Supply the [replay goal](../README.md#reuse-an-offline-split) without batch lists. The agent calls `get_training_validation_test_data` to load the saved assignment. The existing `development()` reader verifies the manifest. A halt blocks both consumers. Resolve uncertain records in the source process and prepare a new reviewed snapshot. Never edit the four files in place.

On the evaluator side, call `evaluation.evaluate_candidate(bundle, manifest_id, final_file=path, detect=detector, detector_id=version)`. Supply a trusted, fixed detector that returns one boolean for each pair of frozen bundle and whole-run readings. The evaluator checks the candidate's development evidence and split, audits clean replay, and counts missed faults and false alarms. Sensitivity is undefined when there are no known faults. The evaluator does not implement an investigation agent or approve a model.
