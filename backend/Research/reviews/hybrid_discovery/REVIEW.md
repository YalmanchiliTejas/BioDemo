# Review of the original constructor

The review used isolated copies of the current uncommitted constructor. It left the original source untouched. The new motor design is an independent runnable probe. Scores across these two environments are not directly comparable.

## Reproduction

From the original repository root, with the calibration test dependencies installed, run the two Python scripts supplied in this directory. Set REVIEW to the directory containing the extracted review scripts.

```sh
PYTHONPATH=.:calibration/src python "$REVIEW/astra.py"
PYTHONPATH=.:calibration/src python "$REVIEW/sol.py"
```

The exact commands used on the review host were

```sh
(cd /private/tmp/arena-bench-review/candidate-1 && PYTHONPATH=.:calibration/src ../env/bin/python probe.py)
(cd /private/tmp/arena-bench-review/candidate-2 && PYTHONPATH=.:calibration/src ../env/bin/python probe.py)
```

## Reproduced findings

Astra used channel descriptions and legal actions to pass every published practice task. It ignored measurement values, the schematic, the manual and validation diagnostics. The runner still fitted historical data. This shows that the policy could skip interpreting them.

```text
stage practice accepted 6 / 6 read/catalog calls 0 positive returns 6
circuit practice accepted 6 / 6 read/catalog calls 0 positive returns 6
```

Astra enumerated the law catalog on seed 31 using default calibration. One structure per rig reached hybrid fitting. A proposed bounded feature was rejected. The environment tested selection among supplied functions.

```text
stage custom bounded feature Invalid action fields.
stage combinations 48 assemble 4 hybridize [('kinematics', 'newton', 'hooke', 'viscous', 'lag')]
circuit custom bounded feature Invalid action fields.
circuit combinations 48 assemble 4 hybridize [('capacitor', 'kirchhoff', 'capacitor_drop', 'ohm', 'lag')]
hybrid options {'anyOf': [{'enum': ['serial', 'bounded', 'joint'], 'type': 'string'}, {'type': 'null'}], 'default': None, 'title': 'Kind'}
```

Sol measured equal undiscounted return with the same frozen result and more accessed data. A cost intended to influence data efficiency must survive the terminal reward.

```text
DATA COST
accepted=True steps=10 batches=4 rows=324 return=0.948951209310
accepted=True steps=10 batches=5 rows=405 return=0.948951209310
same_artifact=True
```

Sol replayed a two-step episode as a demonstration. The export used the default horizon, losing the real terminal penalty and the remaining-budget observation.

```text
DEMONSTRATION BOUNDARY
actual:    truncated=True reward=-2.005
replayed:  truncated=False reward=-0.005
replayed_prompt_remaining_is_one=False
```

## Dropped

Astra 0, Sol 0. Terra reported no confirmed finding. One suspected discrepancy between acceptance and final draws was excluded because the original-environment probe produced no disagreement across 32 keys. Key-path protection is a documented deployment assumption. The original 15 constructor regressions passed.
