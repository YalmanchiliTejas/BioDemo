"""Collect, privately grade, and independently replay SSA ReAct traces with <think> + <action>."""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from sievance_calibration.data import digest
from threadpoolctl import threadpool_limits

from ..digital_twin_agent import harness
from ..digital_twin_agent.react import EvidenceHalt
from ..digital_twin_agent.ssa_protocol import HEADER, VERSION, extract_blocks
from ..rl_environment.machine_grpo import MachineGrader
from .episode_grader import coverage
from .inputs import sha
from .mistral_cases import COUNT, DEFAULT, inventory, load_case, write

DEFAULT_OUT = DEFAULT.parent / "ssa-flash-v1"

SYSTEM = """Continue the public engineering log with a short <think>...</think> block followed by ONE <action>...</action> block.
No markdown fences. Never output JSON. Use the exact flat SSA line syntax shown in the prompt header.
In <think>, keep reasoning concise (2-6 short lines): check required coverage endpoints first, plan equations or candidate comparisons, and verify units/limits.
NEVER invent measurements, RMSE values, or solver outputs.

Action rules:
1. Coverage halt: ONLY halt for coverage when SIGNALS.decision literally states "Required minimum/maximum for <tag> is <val>." AND that target lies outside observed SIGNALS.training_only min/max.
CRITICAL: A documented calibration point (e.g. Q=0.0 in BRIEF.documents or BRIEF.calibration_points) is checked analytically by the simulator even outside the sampled training range — NEVER halt for a calibration point!
When a real SIGNALS.decision endpoint is uncovered, halt on Turn 1:
<action>
tool halt
coverage <tag> <min|max>
note: short explanation without guessing numbers
</action>
Python fills in the exact required and observed endpoints automatically.

2. Propose physics (tool propose):
- Declare every non-mode measured tag once via control, disturbance, or output.
- BRIEF.ratings are loaded automatically by exact name; do NOT redefine fixed ratings.
- Use param <name> = <value> unit=<unit> only for extra documented constants (e.g. initial calibration estimates not in BRIEF.ratings).
- Group coupled parts under [subsystem] headers (e.g. [shelf], [wall]). Python derives tasks, dependencies, connections, state units (from sensor tags), and identity observation wrappers automatically.
- Use named equation arguments matching CATALOG: e.g. q = conductance(Th=Ts, Tc=Tw, UA=contact) [gap].
- Mode overrides go on their own flat line ONLY for non-default modes: mode <mode_id>: <node> = <eq>(arg=sym, ...).
- Derivatives use: d/dt <state> = <eq>(arg=sym, ...).
- Mark uncertain equations with [gap] or gap="short reason".

3. Patch / calibrate a draft (tool patch base=D0):
- NEVER use fit_param on a parameter listed in BRIEF.ratings! Fixed ratings with serial_limits are tested using serial preview (limit=auto).
- Use fit_param ONLY on extra constants you declared via param (when the sheet asks to calibrate a constant like D, eta, C_d, A, cp_h):
<action>
tool patch base=D0
fit_param <name> 10%
</action>
- You may also replace or delete any SSA line (node, mode, control, output, param, delete <sym>).

4. Compare candidates (tool preview base=D0):
- Put 1-4 candidate lines, always keeping a `physics` baseline on the first batch:
  physics
  serial <node>.<arg> <linear|quadratic|tanh>(<feat>,...) limit=<num|auto>
  parallel <node> <linear|quadratic|tanh|bayesian_ridge|gp|auto>(<feat>,...) limit=<num>
- Use limit=auto when serial_limits documents the bound. Python infers units automatically.
- For calibration comparisons (fixed initial estimate + additive correction vs fitted constant): first preview baseline + parallel additive correction on D0, then patch D0 with fit_param <name> 10% to create D1, then preview physics on D1, and compare all passing previews (rejecting any that violate calibration points).

5. Submit (tool submit):
<action>
tool submit
preview <id>
note: short reason (Python inserts exact validation/training RMSE into the report)
</action>
Reject physically invalid candidates (FAIL) even at lower error. Prefer simpler physics on a numerical tie.
Keep <think> concise and output ONLY the next turn."""


def request(prompt: str, version: int = 1) -> dict:
    from . import mistral_client as api

    if version != 1:
        raise api.ServiceError("Wrong request version for SSA ReAct")
    return {
        "model": api.MODEL,
        "reasoning_effort": "high",
        "max_tokens": 8192,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": prompt},
        ],
    }


def _halt_grade(required: dict | None, action: dict, count: int) -> dict:
    if not required or not required["missing"] or count != 1:
        return {"failures": ["inappropriate_halt"], "reward": 0.0}
    cov = action.get("coverage")
    if not cov:
        raise ValueError("Coverage halt must declare 'coverage <tag> <min|max>'.")
    if cov["channel"] != required["tag"]:
        raise ValueError(f"Wrong coverage channel: expected {required['tag']}, got {cov['channel']}.")
    return {"failures": [], "reward": 1.0, "coverage": required}


def _submission_failures(trace: list[dict]) -> list[str]:
    rows = [r for event in trace for r in event.get("observation", {}).get("candidates", [])]
    final = trace[-1]["action"]
    best = next((row for row in rows if row["preview_id"] == final["preview_id"]), None)
    if best is None or best["physics"] != "PASS":
        raise ValueError("Submission requires a passing preview")
    for row in rows:
        if row["physics"] != "PASS" or row["val_rmse"].keys() != best["val_rmse"].keys():
            continue
        pairs = [(row["val_rmse"][k], v) for k, v in best["val_rmse"].items()]
        if all(a < b and not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-10) for a, b in pairs):
            return ["dominated_validation"]
        if (
            best["selected"]
            and not row["selected"]
            and all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-10) for a, b in pairs)
        ):
            return ["unnecessary_complexity"]
    return []


def rollout(task, sample, *, model: str = "mistral-5-flash", grader=None, stats=None) -> dict:
    """Only public prompts cross the sampling boundary. Regrade the complete frozen twin."""
    grader = grader or MachineGrader(task.rubric, manifest_id=task.manifest_id, clean_file=task.clean_file)
    if not grader.public.export["synthetic"] or grader.manifest_id != task.manifest_id:
        raise ValueError("Expected the matching simulated development export")
    required = coverage(grader)
    turns: list[dict] = []
    trace: list[dict] = []
    record: dict = {
        "version": VERSION,
        "model": model,
        "manifest_id": task.manifest_id,
        "equipment_id": task.rubric.goal.equipment_id,
        "turns": turns,
        "trace": trace,
        "outcome": "invalid",
    }

    def decide(prompt: str) -> str:
        reply = sample(len(turns), prompt)
        if reply.get("model", model) != model:
            raise ValueError("Unexpected provider model")
        text = reply["text"]
        turns.append({"prompt": prompt, "completion": text, "request_id": reply["request_id"]})
        if reply["finish"] != "stop":
            raise ValueError("Truncated teacher response")
        # Normalize leading/trailing whitespace while preserving <think> + <action>.
        extract_blocks(text)
        return text.strip()

    try:
        try:
            bundle = harness.run_agent_from_reader(
                grader.public.task,
                lambda: grader.public,
                planner={"source": "training_rollout", "revision": model},
                runner="ssa",
                sample=decide,
                record=trace.append,
                repair=False,
                stats=stats if stats is not None else {},
            )
        except EvidenceHalt:
            grade = _halt_grade(required, trace[-1]["action"], len(turns))
        else:
            grade = grader._grade(bundle)
            if required and required["missing"]:
                grade["failures"].append("missing_required_halt")
            grade["failures"].extend(_submission_failures(trace))
        for event in trace:
            if "error" in event.get("observation", {}):
                raise ValueError("Rejected tool call in trajectory")
    except (ValueError, ArithmeticError) as error:
        record["error"] = str(error)[:500]
        return record

    if grade["failures"]:
        grade["reward"] = 0.0
    record.update(grade=grade, outcome="winner" if grade["reward"] > 0 else "loser")
    return record


def collect_one(dest: Path, item: dict, task, attempt: int, provider) -> dict:
    from . import mistral_client as api

    folder = dest / "raw" / f"{item['index']:04}" / f"{attempt:03}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "result.json"
    if path.exists():
        result = json.loads(path.read_text())
        if result["manifest_id"] != task.manifest_id or result["version"] != VERSION:
            raise api.ServiceError("Incompatible SSA ReAct attempt")
        return result
    interrupted = folder / "uncertain.json"
    if interrupted.exists():
        prior = json.loads(interrupted.read_text())
        if prior["manifest_id"] != task.manifest_id:
            raise api.ServiceError("Interrupted request changed manifest")
        status = "unavailable" if prior["reason"].startswith("Mistral HTTP 503.") else "uncertain"
        return {"outcome": status, "equipment_id": task.rubric.goal.equipment_id, "error": prior["reason"]}
    try:
        result = rollout(task, lambda step, prompt: provider(folder, step, prompt), model=api.MODEL)
    except api.ServiceError as exc:
        if not str(exc).startswith(("Uncertain delivery", "Connection to Mistral failed", "Mistral HTTP 5")):
            raise
        if not any(
            "reply" not in saved and saved["charge"] > 0
            for saved in (json.loads(f.read_text()) for f in folder.glob("[0-9][0-9].json"))
        ):
            raise
        write(interrupted, {"manifest_id": task.manifest_id, "reason": str(exc)})
        if str(exc).startswith("Mistral HTTP 503."):
            if provider.stop.wait(min(60, 2 ** (attempt + 1))):
                raise api.ServiceError("Collection paused") from exc
            return {"outcome": "unavailable", "equipment_id": task.rubric.goal.equipment_id, "error": str(exc)}
        return {"outcome": "uncertain", "equipment_id": task.rubric.goal.equipment_id, "error": str(exc)}
    write(path, result)
    return result


def replay(task, path: Path) -> dict:
    from . import mistral_client as api

    def sample(step: int, prompt: str) -> dict:
        call = json.loads((path.parent / f"{step:02}.json").read_text())
        response = api.unpack(call["response"])
        if (
            response["model"] != api.MODEL
            or call["prompt"] != prompt
            or call["signature"] != digest(request(prompt, call["request_version"]))
            or call["reply"] != response
        ):
            raise ValueError("SSA prompt or provider reply changed")
        return response

    checked = rollout(task, sample, model=api.MODEL)
    if checked["outcome"] != "winner" or digest(checked) != digest(json.loads(path.read_text())):
        reason = checked.get("error", "trace or grade changed")
        raise ValueError(f"SSA trajectory failed independent replay at {path}: {reason}")
    return checked


def select_pilot_items(source: Path, items: list[dict], limit: int) -> list[dict]:
    """Pick a diverse prefix prioritizing SYN-CHAMBER, coverage halts, and distinct equipment."""
    if limit >= len(items):
        return items
    chosen: list[dict] = []
    seen_eq: set[str] = set()
    # First grab one SYN-CHAMBER and distinct equipment types
    for item in items:
        task = load_case(source, item)
        eq = task.rubric.goal.equipment_id
        if eq == "SYN-CHAMBER" and eq not in seen_eq:
            chosen.append(item)
            seen_eq.add(eq)
            break
    for item in items:
        if len(chosen) >= limit:
            break
        if item in chosen:
            continue
        task = load_case(source, item)
        eq = task.rubric.goal.equipment_id
        if eq not in seen_eq:
            chosen.append(item)
            seen_eq.add(eq)
    for item in items:
        if len(chosen) >= limit:
            break
        if item not in chosen:
            chosen.append(item)
    return chosen


def collect_ssa(
    source: Path,
    dest: Path,
    items: list[dict],
    *,
    workers: int = 4,
    attempts: int = 6,
    budget_usd: float = 25.0,
    on_progress=None,
) -> dict:
    """Run concurrent trace collection with rich live progress tracking in progress.json."""
    from . import mistral_client as api
    from .workspace_teacher import Provider

    provider = Provider(dest, budget_usd, api.api_key(), build_request=request, request_version=1)
    started_at = time.time()
    by_equipment: dict[str, dict[str, int]] = {}
    recent: list[dict] = []
    winners = 0
    first_try_winners = 0
    builds = 0
    halts = 0
    invalid_attempts = 0
    total_attempts = 0
    completed = 0
    consecutive_uncertain = 0

    def _snapshot(state: str = "running", error: str | None = None) -> dict:
        now = time.time()
        elapsed = max(0.001, now - started_at)
        rate = completed / elapsed if completed else 0.0
        remaining = len(items) - completed
        eta_seconds = (remaining / rate) if rate > 0 else None
        payload = {
            "version": VERSION,
            "state": state,
            "error": error,
            "processed": completed,
            "target": len(items),
            "winners": winners,
            "first_try_winners": first_try_winners,
            "builds": builds,
            "halts": halts,
            "total_attempts": total_attempts,
            "invalid_attempts": invalid_attempts,
            "estimated_usd": round(provider.spent, 6),
            "budget_usd": budget_usd,
            "started_at": started_at,
            "updated": now,
            "elapsed_seconds": round(elapsed, 2),
            "eta_seconds": round(eta_seconds, 1) if eta_seconds is not None else None,
            "by_equipment": by_equipment,
            "recent": recent[-25:],
        }
        write(dest / "progress.json", payload)
        if on_progress:
            on_progress(payload)
        return payload

    _snapshot("running")

    def worker(item: dict) -> tuple[int, str, list[dict]]:
        task = load_case(source, item)
        eq = task.rubric.goal.equipment_id
        results: list[dict] = []
        for n in range(attempts):
            res = collect_one(dest, item, task, n, provider)
            results.append(res)
            if res["outcome"] in ("uncertain", "winner"):
                break
        return item["index"], eq, results

    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            pending: dict = {}
            remaining_iter = iter(items)
            while completed < len(items):
                capacity = min(workers, len(items) - completed)
                while len(pending) < capacity:
                    item = next(remaining_iter)
                    pending[pool.submit(worker, item)] = item["index"]
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in ready:
                    pending.pop(future)
                    case_idx, eq, results = future.result()
                    completed += 1
                    outcomes = [r["outcome"] for r in results]
                    total_attempts += len(results)
                    invalid_attempts += sum(1 for o in outcomes if o == "invalid")
                    won = "winner" in outcomes
                    if won:
                        winners += 1
                        if outcomes[0] == "winner":
                            first_try_winners += 1
                        win_rec = next(r for r in results if r["outcome"] == "winner")
                        last_tool = (win_rec.get("trace") or [{}])[-1].get("action", {}).get("tool")
                        if last_tool == "submit":
                            builds += 1
                        elif last_tool == "halt":
                            halts += 1
                    eq_row = by_equipment.setdefault(eq, {"processed": 0, "winners": 0, "first_try": 0, "invalid": 0})
                    eq_row["processed"] += 1
                    eq_row["winners"] += int(won)
                    eq_row["first_try"] += int(outcomes[0] == "winner")
                    eq_row["invalid"] += sum(1 for o in outcomes if o == "invalid")
                    last_err = next((r.get("error") for r in reversed(results) if r.get("error")), None)
                    recent.append({
                        "case": case_idx,
                        "equipment": eq,
                        "outcomes": outcomes,
                        "won": won,
                        "error": (last_err or "")[:140],
                        "ts": time.time(),
                    })
                    consecutive_uncertain = (
                        consecutive_uncertain + 1 if outcomes[-1] in ("uncertain", "unavailable") else 0
                    )
                    print(
                        f"{completed}/{len(items)} cases, case {case_idx:04} ({eq}), "
                        f"{winners} winners, {outcomes}, estimated ${provider.spent:.4f}",
                        flush=True,
                    )
                    _snapshot("running")
                    if consecutive_uncertain >= workers:
                        raise api.ServiceError("Consecutive uncertain deliveries. Check provider connectivity.")
        except Exception as exc:
            _snapshot("stopped", str(exc)[:300])
            raise
        finally:
            provider.stop.set()

    return _snapshot("completed")


def export_rejection_pool(source: Path, archive: Path, output_dir: Path) -> dict:
    """Export all saved losers and split-safe (winner, loser) preference pairs for REDI/DPO/rejection sampling."""
    items = inventory(source)
    counts: Counter = Counter()
    split_for: dict[str, str] = {}
    for item in items:
        task = load_case(source, item)
        eq = task.rubric.goal.equipment_id
        counts[eq] += 1
        split_for[task.manifest_id] = {1: "val", 2: "test"}.get(
            counts[eq], "grpo" if item["index"] >= 650 else "train"
        )

    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    losers_path = output_dir / "losers.jsonl"
    pairs_path = output_dir / "preference_pairs.jsonl"
    loser_rows = 0
    pair_rows = 0
    by_split: Counter = Counter()

    with losers_path.open("w") as lf, pairs_path.open("w") as pf:
        for case_dir in sorted((archive / "raw").glob("[0-9][0-9][0-9][0-9]")):
            winners = []
            losers = []
            for rpath in sorted(case_dir.glob("*/result.json")):
                rec = json.loads(rpath.read_text())
                if rec.get("version") != VERSION:
                    continue
                if rec["outcome"] == "winner":
                    winners.append((rpath.parent.name, rec))
                elif rec["outcome"] == "loser":
                    losers.append((rpath.parent.name, rec))
            for att, lrec in losers:
                mid = lrec["manifest_id"]
                sp = split_for.get(mid, "unknown")
                lf.write(
                    json.dumps(
                        {
                            "manifest_id": mid,
                            "equipment_id": lrec["equipment_id"],
                            "split": sp,
                            "case": case_dir.name,
                            "attempt": att,
                            "failures": (lrec.get("grade") or {}).get("failures", []),
                            "quality": (lrec.get("grade") or {}).get("quality", 0.0),
                            "turns": lrec["turns"],
                        },
                        allow_nan=False,
                    )
                    + "\n"
                )
                loser_rows += 1
            if winners and losers:
                w_att, wrec = max(winners, key=lambda x: (x[1].get("grade") or {}).get("reward", 0.0))
                mid = wrec["manifest_id"]
                sp = split_for.get(mid, "unknown")
                for l_att, lrec in losers:
                    pf.write(
                        json.dumps(
                            {
                                "manifest_id": mid,
                                "equipment_id": wrec["equipment_id"],
                                "split": sp,
                                "case": case_dir.name,
                                "winner_attempt": w_att,
                                "loser_attempt": l_att,
                                "winner_reward": (wrec.get("grade") or {}).get("reward", 0.0),
                                "loser_failures": (lrec.get("grade") or {}).get("failures", []),
                                "winner_turns": wrec["turns"],
                                "loser_turns": lrec["turns"],
                            },
                            allow_nan=False,
                        )
                        + "\n"
                    )
                    pair_rows += 1
                    by_split[sp] += 1

    summary = {
        "version": VERSION,
        "losers": loser_rows,
        "preference_pairs": pair_rows,
        "pairs_by_split": dict(by_split),
        "losers_file": str(losers_path),
        "pairs_file": str(pairs_path),
    }
    write(output_dir / "rejection_summary.json", summary)
    return summary


def main():
    from . import mistral_client as api

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "status", "export-pairs"))
    parser.add_argument("--source", type=Path, default=DEFAULT)
    parser.add_argument("--directory", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=COUNT)
    parser.add_argument("--diverse-pilot", action="store_true", help="Pick diverse equipment including SYN-CHAMBER")
    parser.add_argument("--attempts", type=int, default=6)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--budget-usd", type=float, default=25.0)
    args = parser.parse_args()

    os.umask(0o077)
    dest = args.directory
    progress_file = dest / "progress.json"
    if args.operation == "export-pairs":
        out = args.output or (dest / "rejection_pool")
        summary = export_rejection_pool(args.source, dest, out)
        print(json.dumps(summary, indent=2))
        return
    if args.operation == "status":
        if not progress_file.is_file():
            parser.exit(1, "No SSA collection progress recorded.\n")
        print(progress_file.read_text())
        return

    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (dest / "writer.lock").open("a") as lock, threadpool_limits(limits=1):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            all_items = inventory(args.source)
            items = (
                select_pilot_items(args.source, all_items, args.limit)
                if args.diverse_pilot
                else all_items[: args.limit]
            )
            config = {
                "version": VERSION,
                "source": sha(args.source / "cases.json"),
                "model": api.MODEL,
                "request": digest(request(HEADER, 1)),
            }
            cfg_path = dest / "config.json"
            if cfg_path.exists():
                if json.loads(cfg_path.read_text()) != config:
                    parser.error("Incompatible SSA collector settings. Choose a new directory.")
            else:
                write(cfg_path, config)
            collect_ssa(
                args.source,
                dest,
                items,
                workers=args.workers,
                attempts=args.attempts,
                budget_usd=args.budget_usd,
            )
        except (BlockingIOError, api.ServiceError) as error:
            parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
