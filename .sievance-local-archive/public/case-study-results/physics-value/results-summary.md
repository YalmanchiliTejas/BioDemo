# Physical-model comparison: case-study evidence sheet

Run status: **complete**. 192/192 attempts executed; 179 scored submissions; 83 pairs completed both arms.

Model in both arms: `modal/zai-org/GLM-5.3`.

Exploratory comparison on synthetic development cases. Authored mechanism matches are not independently verified real-world causal accuracy. Simulated assay effort is not measured engineer time. Input preparation and model-setup effort were not timed. Failed attempts and abstentions remain visible. Earlier calibration and interrupted interface-development runs are retained separately and excluded from the primary counts.

| Endpoint | A: numerical tools | B: numerical tools + physical models |
| --- | --- | --- |
| Top-ranked authored mechanism matches | 11 / 24 attempts | 14 / 24 attempts |
| Feasible selected actions | 10 / 24 attempts | 14 / 24 attempts |
| Verified simulated full-batch outcomes | 10 / 24 attempts | 11 / 24 attempts |
| Warnings and abstentions | 12 true warnings; 7 false alarms; 2 misses; 0 true negatives; 0 abstentions | 16 true warnings; 8 false alarms; 0 misses; 0 true negatives; 0 abstentions |

Failed or unsubmitted attempts remain in the denominators. Diagnosis set sizes and execution coverage must accompany mechanism matches; these labels do not establish uniquely identifiable real causes.

Pre-transfer characterization requests were recorded, not experimentally executed in this trial. A deferral is not proof that the agent discovered or prevented a receiving-site failure.

Simulated resolution means satisfying the declared full-batch constraints and observing a synthetic verification endpoint. It is not proof of equipment repair, root-cause correction or measured engineer time saved.

Optimization regret is meaningful within a process domain only; the dollar and vial-throughput objectives are not averaged together.

These are inspected synthetic development cases with one run per condition and no independent scientific adjudication. Report the result as an exploratory restricted-tool agent comparison.

Exact source receipt SHA-256: `1bf90c29bfe0ed1d7bb967162d8de47ada287efa5fe348831e53cac30764dca7`.
Dataset manifest SHA-256: `145d628546992fd30d0f9d02643501b3b3bf7fa294fce62949006a411748ea93`.

## Completion and paired-quality sensitivity

Scored decisions: A 83/96; B 96/96.

Among 17 same-case pairs with both submissions, optimization: A 10, B 10 feasible actions.
Among 22 same-case pairs with both submissions, resolution: A 10, B 9 verified simulated outcomes.

Descriptive post-run sensitivity analysis conditional on both arms submitting, alongside all-attempt primary counts.

B warned on every case, including all 8 physical-outcome controls. This matches an always-warn policy and does not establish useful pre-transfer discrimination.

## Separate development receipts

- agent-connectivity-20261027: 2 attempts, 0 scored submissions; complete. Excluded from the primary comparison.
- agent-connectivity-20261027-low: 2 attempts, 2 scored submissions; complete. Excluded from the primary comparison.
- agent-comparison-20261027: 148 attempts, 137 scored submissions; interrupted_for_shared_schema_correction. Excluded from the primary comparison.

The shared submission schema was revised to exact public-ID enums after identifying formatting-repair overhead. No data, physical model, outcome rubric or execution ceiling was changed for the final comparison.
