# Equipment equation coverage

The [reference index](reference.json) records the source file hash, version, status, source citations and all model and equation IDs. The supplied file labels version 0.1.0 as unvalidated engineering templates. Its mathematical notation is never executed as code.

The index covers 146 records in 30 models. The agent implements 22 records as 26 scalar outputs. Four equations have two outputs each. The remaining 124 records have metadata only. A matching equipment name in the older research catalog does not imply implementation of a new source equation.

| Model ID | Source records implemented | Outputs | Limits |
| --- | ---: | ---: | --- |
| `pipe` | 5 | 6 | The scalar friction calculation rejects the transition region. |
| `pump` | 5 | 7 | Affinity and power records each expose two separate results. |
| `valve` | 2 | 2 | The actuator output is an instantaneous derivative. |
| `heat_exchanger` | 7 | 8 | The jacket output is a derivative. The agent retains the existing `heat` alias. |
| `compressor` | 3 | 3 | The isentropic relation assumes ideal gas compression. |

The [implementation](equipment.py) uses explicit functions. The metadata supplies symbol units, source conditions, extra calibration requirements and equation IDs. The pipe solver uses a conservative regime split at Reynolds numbers 2300 and 4000. These are implementation choices. The source requires separate treatment of the transition region. The scalar functions do not integrate state trajectories or verify that a physical machine meets the assumptions.

## Inspect the library

Run these commands from the repository root. The first command compares the bundled index with the original JSON. The agent lookup also reads the original when available and identifies the source of each row.

```sh
python -m backend.Research.digital_twin_agent.reference "$HOME/Downloads/Sievance_Biomanufacturing_Equation_Library.json"
python -m backend.Research.digital_twin_agent inventory
python -m backend.Research.digital_twin_agent catalog pump
```

In the inventory, each source ID maps to its callable output IDs. In the catalog, check `output_symbol`, input units, the source assumption and `requires_calibration` before selecting a model. A calibration flag identifies an evidence requirement. The software cannot establish that the device was calibrated.

## Replay a synthetic pump example

Use a [ready simulation export](README.md) for each split. This example expects `flow` in L/min, `rise` in Pa and measured `shaft` in W. The source must identify the pressure difference and the equipment revision. The example values come from the synthetic test fixture.

Save the request as `task.json`.

```json
{
  "use": "equipment_replay", "family": "pump", "target": "shaft", "output_unit": "W",
  "equipment_id": "bench", "equipment_revision": "v1", "decision": "Compare power replay",
  "max_mean_batch_rmse": 0.25, "max_offset": 1.0, "horizon": "whole_batch",
  "parameters": {"eta": {"value": 0.8, "unit": "1", "source": "synthetic-rating"}},
  "train": ["R1"], "selection": ["R2"], "reserved": ["R3"], "suspected_faults": []
}
```

Save this plan as `plan.json`. Fixed parameters belong to the request. The agent cannot replace them with guessed values. Bind each remaining input to a distinct measurement channel. Each batch needs at least four aligned observations per channel.

```json
{"equation":"pump.power.P_shaft","inputs":{"Q":"flow","DeltaP":"rise"}}
```

Run the [build and independent audit commands](README.md). To run a self-contained example without creating the exports yourself, use the integration tests.

```sh
python -m pytest -q backend/Research/digital_twin_agent/tests/test_equipment_replay.py
```

Equipment replay converts L/min to cubic metres per second and rpm to revolutions per second when the function requests those units. Other units must match. The review package records conversions and channel ranges.

The default `max_offset` is zero. A positive limit permits a constant correction in output units. Training averages the within-run mean errors with equal weight per run and clips the result to that limit. Selection keeps the correction only if it lowers mean batch RMSE. Testing reuses the frozen value even if the uncorrected model would score better on those runs.

Inspect `physics_rmse`, `offset`, `mean_batch_rmse` and `outside_training_range`. A passing error check still requires human review. The synthetic checks establish software behavior only. They do not establish predictive accuracy, uncertainty coverage, process suitability or authorization to operate equipment.
