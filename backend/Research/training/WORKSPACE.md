# Compiled machine workspaces

Local Inkling and the Python harness default to the original ReAct loop (`legacy`).
To opt into compiled workspaces, pass `--runner workspace` to the CLI or
`runner="workspace"` to `harness.run_agent`, `run_agent_from_split` or
`run_agent_from_reader`. The dedicated workspace collector and episode trainer
select this format explicitly. Use the same prepared manifest and decision budget for an A/B comparison.
Report grader pass rate, calls, prompt bytes, wall time and candidate count. A single
workspace decision may execute several calibrations, so call counts alone can mislead.

## What the model sees

1. One formulation snapshot contains the brief, unlabeled engineering evidence,
   training-only channel profiles, batch counts and executable signatures. The model
   returns a complete machine, task assignments and initial equations. An explicitly
   unsupported required operating point can justify an immediate halt.
2. Python compiles and fits C0 using the existing engine. It reads validation
   measurements only to score and compare. The grader keeps separate practice runs,
   annotations, the reference and its tolerances outside the prompts.
3. Each refinement call receives the current spec, a ledger and deterministic lessons.
   Up to four proposals run concurrently in a batch, with IDs assigned in input order.
   A proposal replaces corrections on its base physics. The ledger records proposed
   and selected corrections separately because the solver can retain a simpler fit.
   A catalog request uses `{"op":"revise_physics","base":"C0","catalog":true}`.
   A revision supplies a complete new physical formulation and keeps earlier candidates.
   Submission freezes an existing passing candidate. A halt returns no candidate.

The default budget is six decisions and eight candidates. Every refinement includes
a deterministic reference clock and fit costs in `[BUDGET]`. Oversized snapshots fail at
64 KiB rather than silently dropping evidence. The noise proxy is the median absolute
second difference within training batches. Excitation can also raise it. Correlations
are signed linear and squared-feature correlations. The generalization gap is validation
RMSE minus training RMSE, separately for each output. Changes in batch means and
variance ranges are drift indicators, not a formal stationarity test. Public PASS
covers implemented checks only. The additional absolute-delta check recognizes
the synthetic instrument sheet's fixed-rating ten-percent clause. Other arbitrary
document text does not become a mathematical constraint automatically.
