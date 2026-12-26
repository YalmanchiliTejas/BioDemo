# Optimized ReAct handoff

The job is to spend fewer model calls reaching an independently testable machine design. The existing development split is the only input. No new ingestion is involved.

## Implementation checklist

- [x] Keep legacy as default. Choose `runner="optimized"` in the harness or `--runner optimized` on the build CLI. Leave preprocessing unchanged.
- [x] Verify the prepared development split before sampling. Bootstrap public equipment, executable catalog, signal statistics, training-only excitation and noise proxies. See `optimized.run` and `workspace.evidence`.
- [x] Compile machine, tasks and equation graph in one proposal. Automatically run physical checks, baseline fit, gaps, residual analysis and leave-one-batch-out replay. Preserve each draft by ID.
- [x] Apply a JSON Merge Patch to a draft and repeat the checks. Require a passing base to compare designs.
- [x] Compare one to four designs concurrently. Reuse the physical baseline and memoize identical plans within an episode. Preserve request order, failing siblings and exact scores.
- [x] Allow submission of an eligible preview with reason, or halt with reason. Preserve frozen Bundle and independent structure and sealed replay checks.
- [x] Add trusted read-only extension hooks. The summary callback and diagnostic probes receive copies of public state. They have no access to the grader through this interface.
- [x] Keep two fixed examples and fixed episode evidence. Append reduced action references, scores, failures and lessons. Regenerate only the final NEXT line and completion cue.
- [x] Validate 1–3 short evidence lines, legal tools, IDs and budgets in Python. Offer per-turn JSON schema via `--constrained` or a single repair on unconstrained calls. Require served revision and runtime pass/token counters.
- [x] Compare both policies on the same split, including failed calls and sealed replay outcomes. Record numerical fit calls including folds and residual learners.

## Why this design

**Model the Domain** gives each draft a stable ID and makes preview eligibility a Python decision. **Separate Before Serializing Shared State** keeps parallel fits independent and assigns IDs in request order. **Prove It Works** requires replay before export and a separate sealed benchmark. A shorter action menu keeps startup simple. The reviewer can inspect each recorded decision, patch one field, or use the old runner on the same export. The trade-off is a larger first proposal. A shorter history also means fewer opportunities for prefix reuse.

## Reproduction

Run from the repository root. For token counts, supply the pinned Inkling tokenizer in the indicated cache location. Add `--served --port 30000` to exercise a compatible metered model server.

```bash
export PYTHONPATH="$PWD:$PWD/calibration/src"
py=.venv/bin/python
"$py" -m backend.Research.digital_twin_agent.react_benchmark --repeats 5 --tokenizer .cache/optimized-react/tokenizer.json
"$py" -m pytest -q backend/Research/digital_twin_agent/tests
```

Five scripted pairs used the same synthetic chamber and real solvers. Both passed all five structure and sealed checks. The local report is `.cache/optimized-react/ab-final.json`. This measures orchestration with predetermined decisions. Raw Inkling accuracy, measured KV reuse, GPU latency and paid inference savings remain unmeasured.

| Median metric | Legacy | Optimized |
|---|---:|---:|
| Turns | 18 | 3 |
| Invalid actions / repairs | 0 / 0 | 0 / 0 |
| Numerical fits / plan cache hits | 10 / 0 | 7 / 0 |
| Wall / solver / LLM seconds | 3.633 / 3.451 / 0 | 3.212 / 3.033 / 0 |
| Estimated reusable prefix | 89.3% | 59.4% |
| Uncached prefill / decode tokens | 11,306 / 1,512 | 4,310 / 1,399 |
| Estimated layer-tokens at 48 per token | 615,264 | 274,032 |

Shelf and wall RMSE matched at 3.2484 × 10⁻⁹ K and 2.8021 × 10⁻⁹ K. The script used the same decisions in both arms. Estimated layer-tokens fell by 55.5%. The prefix fraction fell because there are fewer repeated prompts. Absolute uncached prefill fell by 6,996 tokens. The estimate assumes the longest previous matching token prefix stays cached. Concurrent fit times count their wall-time union.

## Interrogation

Three independent reviews used copies of the implementation. Reproductions are under `.cache/optimized-react/probes`. Run each with the Python interpreter and import path above. The prefixes identify the reviewer. Eleven findings were verified before fixes. Zero findings were dropped from each review. Training batch IDs in the training-only fold summary were inspected and are permitted.

| Probe | Before | Resolution |
|---|---|---|
| 1-probe.py | False 99999.123 RMSE accepted, 2 fits reported versus 21 measured | Check selected score and instrument actual fits across threads |
| 1-provenance.py | Frozen model and depth missing, 150 tokens unreported | Record resolved model, depth and metered usage |
| 1-strict.py | Accepted 72,082 bytes and padded diagnoses | Limit UTF-8 bytes and raw line length |
| 2-rating.py | Identity alias permitted 2× documented serial limit | Follow rating aliases through identity nodes |
| 2-chamber.py | Declared 2 W/K against a 1 W/K limit | Bind explicit equipment limits to rating keys |
| 2-replay.py | One out-of-bounds state aborted both arms | Report the replay failure and keep paired costs |
| 3-legacy2.py | CLI namespace hid release version | Separate parsed arguments from protocol module |
| 3-probe.py | Swapped coverage endpoints earned 1.0 | Bind required and observed numbers to their labels |
| 3-rmse.py | Swapped preview scores earned 0.982 | Check explicit preview score citations |
| 3-provider.py | Wrong provider model exported as Flash | Verify provider model on collection and replay |

Documentation must supply structured serial limits or a supported bench declaration. Evidence checks cover exact citations and typed constraints. They cannot establish the truth of arbitrary prose.
