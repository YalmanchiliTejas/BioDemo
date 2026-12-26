# Build a twin with Mistral

Use this backend pilot to prepare a candidate for engineering review from a verified offline split.
Mistral proposes actions. Python runs the existing fitting and physics checks locally, freezes a candidate
and separately evaluates it against later batches. There is no GPU, fine-tuning or web server requirement.

## Run the synthetic chamber

From a clean checkout of this repository, use Python 3.11–3.13 on Linux or macOS.
Set `MISTRAL_API_KEY` in your environment or a local ignored `.env.local` file at the
repository root. The shell takes precedence, followed by `.env.local` and `.env`.
Keep the key out of commands, Git, and output files.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install ./calibration -r backend/Research/digital_twin_agent/requirements.txt
mkdir -p twin-runs
run=$(mktemp -d twin-runs/chamber.XXXXXXXX)
agent=backend.Research.digital_twin_agent
manifest=$(python -m "${agent}.machine_example" "$run")
python -m "$agent" build --provider mistral \
  --manifest-id "$manifest" --task "$run/goal.json" \
  --export "$run/split/development/clean.json" --output "$run/candidate.json"
```

The build makes paid requests to Mistral. It defaults to `mistral-5-flash`, six actions
and one repair within that budget. Use `--model` for another authorized Mistral model ID,
`--max-steps` to change the action budget or `--no-repair` to disable repair.
Each action sends the public log again, so more turns increase latency and cost.
A deliberate halt, transport error or exhausted budget exits without a candidate.
Review the reason before retrying. An interrupted HTTP request may still be billable.

The default `--runner ssa` accepts short equation and tool statements. Python derives the
machine plan and renders numeric reports from the ledger. Use `--runner optimized` for
the stricter JSON protocol. The existing offline `--plan` and local Inkling `--revision`
modes remain separate. The hosted path requires a machine goal and a verified split.

## Evaluate locally

After a successful build, run the evaluator with its separately authorized test file.
This makes no model calls.

```sh
python -m "$agent" audit --candidate "$run/candidate.json" \
  --export "$run/split/evaluator/final_test.json" --output "$run/audit.json"
```

Read `status`, `output_limits`, `audit.rmse`, `missing_test_modes` and `selection_review`.
A blocked result needs investigation. A result marked `review_required` met the replay
threshold and still requires engineering review. A successful command only means
the report was written. Supply an independently prepared `--structure` key for
a structural audit. Neither command authorizes changes to equipment.

## Use an approved split

Follow [offline preparation](data_preprocessing/README.md). Keep the trusted manifest ID
apart from the export. Give the builder only a machine goal and the matching development file.
Keep evaluator, restricted and answer-key files outside the builder's access.
Use the two commands above with your own paths and a new output location.

Using `--provider mistral` authorizes disclosure of the equipment brief, document excerpts,
channel names, ratings, training statistics, equation signatures, prior tool observations,
and any repair excerpt to Mistral. Review these fields before sending. Free-text
documents are not automatically de-identified. The harness removes channel role labels
and private tolerances from the prompt and keeps raw batch histories and test readings local.
The candidate and audit files may still contain sensitive local evidence.

Inspect `candidate.planner` for provider, model, manifest, protocol, actions, request IDs,
request hashes, token usage, repairs, fit counts and timings. Use `candidate_id` to match
the audit to the frozen artifact. Monitor time to first candidate, calls per build,
review flags and held-out errors before expanding the pilot.

## Call from Python

```python
from backend.Research.digital_twin_agent.hosted import build_mistral

bundle = build_mistral(goal, manifest_id=manifest_id, clean_file=development_path)
bundle.intact()
```

The caller controls the authorized files. Keep this interface behind the caller's
access checks. No uploaded path or arbitrary provider URL is accepted from a network client.
