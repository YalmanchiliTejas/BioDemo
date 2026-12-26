"""Paired ReAct benchmark with an independent sealed audit of a synthetic chamber.

Run from the repository root with PYTHONPATH=.:calibration/src and the training venv.

python -m backend.Research.digital_twin_agent.react_benchmark --repeats 5 --tokenizer /path/to/tokenizer.json
python -m backend.Research.digital_twin_agent.react_benchmark --served --port 30000 --tokenizer /path/to/tokenizer.json

The default script exercises the real verification, calibration and scoring code.
Only --served measures model behavior. The prefix estimate assumes exact token
reuse and no eviction within an episode. It is not server cache telemetry.
"""

import argparse
import json
from contextlib import ExitStack, contextmanager
from functools import partial
from hashlib import sha256
from os.path import commonprefix
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from ..rl_environment.discovery.pilot import local_request
from ..rl_environment.runtime_meter import check_response
from ..training.machine_demo import actions
from . import harness, machine_actions, machine_example, model_selection
from .data_preprocessing.evaluation import verified_final
from .data_preprocessing.pipeline import CLEAN, FINAL
from .machine import Equipment
from .react import EvidenceHalt
from .residuals import ResidualModel
from .structure import StructureKey, unlabeled

MODEL = "thinkingmachines/Inkling-2-Mini-Base"
REVISION = "b733a3f3232b24bf3f8015d80ca16705d972d40a"
TOKENIZER_SHA256 = "7f332727f9a3f093dd452a39cc978e6757627e5dad1b0673aa4e75174f236dd6"


def token_cost(calls, encode):
    """Count every call, including failed attempts and one-shot repairs."""
    prefixes = []
    prefill = cached = decode = 0
    for prompt, completion, reported in calls:
        ids = encode(prompt)
        if reported is not None and reported != len(ids):
            raise ValueError("Server prompt token count disagrees with local tokenizer")
        cached += max((len(commonprefix([prev, ids])) for prev in prefixes), default=0)
        prefixes.append(ids)
        prefill += len(ids)
        decode += completion if isinstance(completion, int) else len(encode(completion))
    return {
        "prompt_tokens": prefill,
        "prefix_cache_hit_ratio": cached / prefill if prefill else 0,
        "reused_prefix_tokens": cached,
        "uncached_prefill_tokens": prefill - cached,
        "decode_tokens": decode,
        "effective_layer_tokens": (prefill - cached + decode) * 48,
    }


def _union_seconds(intervals):
    """Count simultaneous solver wall time once."""
    end = seconds = 0
    for left, right in sorted(intervals):
        seconds += max(0, right - max(end, left))
        end = max(end, right)
    return seconds


@contextmanager
def _measure_fits():
    """Instrument only this isolated benchmark process, including its worker threads."""
    from . import optimized_engine

    intervals = []

    def timed(fn):
        def measure(*args, **kwargs):
            start = perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                intervals.append((start, perf_counter()))

        return measure

    with ExitStack() as stack:
        for module in (machine_actions, model_selection, optimized_engine):
            if hasattr(module, "fit_machine"):
                stack.enter_context(patch.object(module, "fit_machine", timed(module.fit_machine)))
        stack.enter_context(patch.object(ResidualModel, "fit", staticmethod(timed(ResidualModel.fit))))
        yield intervals


def _script(runner, plan):
    """Both scripts compare the same baseline and the same bounded serial correction."""
    if runner == "legacy":
        commands = list(actions(plan))
        commands.insert(
            next(i for i, c in enumerate(commands) if c["tool"] == "identify_gaps") + 1,
            {"tool": "analyze_residuals"},
        )
        scripted = iter(commands)
        return lambda prompt: next(scripted)

    def optimized(prompt):
        episode = prompt.split("BEGIN EPISODE\n", 1)[1]
        if "\nObservation " in episode:
            row = json.loads(episode.rsplit("\nObservation ", 1)[-1].splitlines()[0])
            if "candidates" in row:
                chosen = row["candidates"][1]
                if chosen["physics"] != "PASS":
                    return {"tool": "halt_with_reason", "diagnosis": ["Bounded correction FAIL."],
                            "reason": "The proposed correction failed validation."}
                value = chosen["val_rmse"]["shelf_probe"]
                return {
                    "tool": "submit",
                    "preview_id": chosen["preview_id"],
                    "reason": "Bounded contact improves both validation errors.",
                    "diagnosis": [f"Shelf validation RMSE is {value}."],
                }
            return {
                "tool": "preview_batch",
                "base": "D0",
                "candidates": [{}, {"hybrids": plan["hybrids"]}],
                "diagnosis": ["D0 physics PASS. Compare fixed and bounded contact."],
            }
        return dict(
            tool="propose_physics",
            diagnosis=["Compare 5 training batches for the coupled chamber."],
            **{k: plan[k] for k in ("machine", "tasks", "graph")},
        )

    return optimized


def _episode(runner, goal, clean, manifest, plan, encode, request=None, constrained=False):
    calls, accepted, stats = [], [], {}
    elapsed = 0.0
    policy = _script(runner, plan) if request is None else None

    def sample(prompt):
        reply = json.dumps(policy(prompt), separators=(",", ":"), allow_nan=False)
        calls.append((prompt, reply, None))
        return reply

    def serve(path, body=None):
        nonlocal elapsed
        start = perf_counter()
        try:
            reply = request(path, body)
        finally:
            elapsed += perf_counter() - start
        if path == "/v1/completions":
            try:
                check_response(reply, maximum=body["max_tokens"], depth=3, require_tokens=True)
            except ValueError as exc:
                raise RuntimeError("Invalid Inkling token or pass counters") from exc
            calls.append(
                (body["prompt"], reply["usage"]["completion_tokens"], reply["usage"].get("prompt_tokens"))
            )
        return reply

    if request is None:
        kwargs = {"planner": {"source": "checkpoint_evaluation", "revision": "scripted"}, "sample": sample}
    else:
        kwargs = {"planner": {"model": MODEL, "revision": REVISION, "depth": 3}, "request": serve}
    if runner == "legacy":
        kwargs["observe_action"] = accepted.append
    else:
        kwargs.update(stats=stats, constrained=constrained)

    bundle, outcome, error = None, "submitted", None
    with _measure_fits() as intervals:
        start = perf_counter()
        try:
            bundle = harness.run_agent_from_split(
                goal, manifest_id=manifest, clean_file=clean, runner=runner, **kwargs
            )
        except EvidenceHalt as exc:
            outcome, error = "halt", exc.reason
        except ValueError as exc:
            outcome, error = "rejected", str(exc)
        duration = perf_counter() - start
    turns = len(calls)
    invalid = stats.get("invalid_actions", 0) if runner == "optimized" else turns - len(accepted)
    repairs = stats.get("repairs", 0)
    report = dict(
        runner=runner,
        status=outcome,
        error=error,
        turns=turns,
        invalid_actions=invalid,
        invalid_action_rate=invalid / max(1, turns),
        repairs=repairs,
        repair_rate=repairs / max(1, turns),
        solver_fits=len(intervals),
        cache_hits=stats.get("cache_hits", 0),
        wall_seconds=duration,
        llm_seconds=elapsed,
        solver_seconds=_union_seconds(intervals),
        **token_cost(calls, encode),
    )
    return report, bundle


def benchmark(*, repeats=1, tokenizer=None, request=None, constrained=False):
    """Alternate arm order and defer every sealed check until all candidates are frozen."""
    if repeats < 1 or (request is not None and not tokenizer) or (constrained and request is None):
        raise ValueError(
            "Use positive repeats and a local tokenizer for served runs. Constraints require --served."
        )
    if tokenizer:
        from tokenizers import Tokenizer

        tokenizer_id = sha256(Path(tokenizer).read_bytes()).hexdigest()
        if request is not None and tokenizer_id != TOKENIZER_SHA256:
            raise ValueError("Use tokenizer.json from the pinned Inkling revision for served comparisons")
        codec = Tokenizer.from_file(str(tokenizer))
        codec.no_truncation()
        codec.no_padding()

        def encode(text):
            return codec.encode(text, add_special_tokens=False).ids
    else:
        tokenizer_id = "utf8-byte-proxy"
        encode = str.encode

    with TemporaryDirectory() as root:
        base = Path(root)
        goal, plan, manifest = machine_example.example(base)
        goal["equipment"] = unlabeled(Equipment.model_validate(goal["equipment"])).model_dump(
            mode="json", exclude_none=True
        )
        pending = []
        arms = ("legacy", "optimized")
        for i in range(repeats):
            for runner in arms if i % 2 == 0 else reversed(arms):
                report, bundle = _episode(
                    runner, goal, base / "split" / CLEAN, manifest, plan, encode, request, constrained
                )
                report["repeat"] = i + 1
                pending.append((report, bundle))

        structure = StructureKey.model_validate(machine_example.structure_key())
        for report, bundle in pending:
            if bundle is None:
                report.update(audit_status="no_submission", audit_pass=False, structure_pass=None, rmse=None)
                continue
            sealed = verified_final(bundle, manifest, final_file=base / "split" / FINAL)["sealed_eval"]
            try:
                result = harness.audit(bundle, sealed, structure=structure)
            except ValueError as exc:
                if not str(exc).endswith("outside its physical bounds."):
                    raise
                report.update(candidate_id=bundle.candidate_id, audit_status="physical_violation",
                              audit_pass=False, structure_pass=structure.compare(bundle.candidate.plan)["passed"],
                              rmse=None, audit_error=str(exc))
                continue
            report.update(
                candidate_id=bundle.candidate_id,
                audit_status=result["status"],
                audit_pass=result["meets_replay_error_limit"],
                structure_pass=result["structure"]["passed"],
                rmse=result.get("audit", {}).get("rmse"),
            )
    rows = [r for r, _ in pending]
    summary = {}
    for arm in arms:
        trials = [r for r in rows if r["runner"] == arm]
        summary[arm] = {"audit_passes": sum(r["audit_pass"] for r in trials)}
        for key in (
            "wall_seconds",
            "solver_seconds",
            "llm_seconds",
            "turns",
            "invalid_action_rate",
            "repair_rate",
            "solver_fits",
            "cache_hits",
            "prefix_cache_hit_ratio",
            "uncached_prefill_tokens",
            "decode_tokens",
            "effective_layer_tokens",
        ):
            values = [r[key] for r in trials]
            summary[arm][key] = {"median": median(values), "min": min(values), "max": max(values)}
    return {
        "mode": "scripted" if request is None else "served",
        "manifest_id": manifest,
        "equipment": goal["equipment_id"],
        "effective_layers": 48,
        "repeats": repeats,
        "model": None if request is None else MODEL,
        "revision": None if request is None else REVISION,
        "constrained": constrained,
        "tokenizer": tokenizer_id,
        "token_source": (
            "server decode and local tokenization"
            if request is not None
            else "scripted local tokenization estimate"
            if tokenizer
            else "scripted byte proxy only"
        ),
        "prefix_method": "Longest token prefix shared with any prior prompt in this episode, cold first turn",
        "fit_method": "Union of fit_machine and ResidualModel.fit wall intervals including LOBO",
        "summary": summary,
        "runs": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument(
        "--tokenizer", type=Path, help="Local Inkling tokenizer.json. Defaults to byte proxy offline."
    )
    parser.add_argument(
        "--served", action="store_true", help=f"Require {MODEL} at {REVISION} with three-pass telemetry"
    )
    parser.add_argument("--port", type=int, default=30000)
    parser.add_argument("--constrained", action="store_true")
    args = parser.parse_args()
    report = benchmark(
        repeats=args.repeats,
        tokenizer=args.tokenizer,
        request=partial(local_request, args.port) if args.served else None,
        constrained=args.constrained,
    )
    print(json.dumps(report, indent=2, allow_nan=False))
    if any(not run["audit_pass"] for run in report["runs"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
