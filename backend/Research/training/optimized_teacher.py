"""Collect and replay isolated, public optimized ReAct decisions from mechanical simulations."""

import argparse
import fcntl
import json
import math
import os
import re
from pathlib import Path

from sievance_calibration.data import digest
from threadpoolctl import threadpool_limits

from ..digital_twin_agent import harness
from ..digital_twin_agent.optimized_protocol import HEADER, NUMBER, VERSION
from ..digital_twin_agent.react import EvidenceHalt
from ..digital_twin_agent.workspace import unique
from ..rl_environment.machine_grpo import MachineGrader
from .episode_grader import coverage, submission_checks
from .inputs import sha
from .mistral_cases import COUNT, DEFAULT, inventory, write

DEFAULT_OUT = DEFAULT.parent / "optimized-flash-v2"
SYSTEM = """Continue the public engineering log with ONE compact JSON tool call, no markdown.
The NEXT line lists legal tools. Include diagnosis as one to three short strings, each
citing an exact public measurement or constraint status. Never invent readings or scores.
If the explicitly required operating endpoint is outside observed support, halt immediately.
In a coverage halt write "Required <tag> <target>. Observed <tag> <observed>." in reason.
Use exact endpoints without rounding. For comparisons put each preview and its RMSE together.
Otherwise infer the machine from the brief. Keep documented ratings fixed and use exact units.
Mark uncertain terms as gaps and retain a physics-only alternative. Compare the baseline and
bounded corrections together in preview_batch. Use measured features and respect limits.
If a calibration comparison is requested, test an additive correction on the fixed initial
estimate and a separate fitted constant via patch_physics. Inspect all calibration checks.
Reject physically invalid candidates even at lower error. Prefer simpler designs on a tie.
For submit cite the selected validation RMSE exactly in diagnosis and explain the choice.
Use only declared fields. Leave ratings unchanged and refer to them by exact name. Do not copy
serial_limits into machine. For serial hybrids use target equal to the equation input slot, NOT
a parameter name. Use only the key hybrids inside a design (or {} for physics). A graph has nodes
and optional rates. A mode override goes under modes on its node. State initial is a tag or a number.
Do not solve the optimizer yourself. Let the simulator fit and compare. Keep requests compact.
Do not include private analysis in your reply."""


FORMAT_GUIDE = """
Output ONLY the next action. Do not re-derive numeric fits. Aim for one proposal, one batch and one submit.
All string fields are at most 240 characters. Include {"diagnosis":["<exact train_batches> training batches."]}
as a field on the first action. Each later diagnosis line must cite a displayed number or actual PASS/FAIL.
Use these exact keys and placements. Omit unused optional fields. No extras.
propose_physics:
machine = {boundary,source,subsystems:{id:description},connections:[[id,id]],controls:[tag],disturbances:[tag],
states:{id:{unit,source,initial,bounds}},parameters:{id:{value,unit,source,fit_bounds}},outputs:{tag:symbol}}
BRIEF.ratings are already loaded by name. NEVER write machine.ratings. No role, source or unit on task entries.
tasks = {id:{purpose,subsystem,states:[state],outputs:[tag],depends_on:[task_id]}}
graph = {nodes:{symbol:{task,equation,inputs:{argument:symbol},source,certainty,rationale,gap,modes}},rates:{state:node}}
No graph.connections. Node certainty must be "law", "empirical" or "hypothesis". Use strings for gap and rationale.
For direct algebraic outputs omit states and rates. Distinguish output tags from their computed symbols.
patch_physics: base is a draft ID. Example patch={"graph":{"nodes":{"p":{"gap":"unknown bias"}}}}.
Only machine, tasks or graph can be patched. Never patch in a hybrid. Use preview_batch to try corrections.
preview_batch: base is a passing draft ID. Example candidates=[{},{"hybrids":{"p":{"architecture":"parallel",
"learner":"linear","features":["u"],"unit":"W","limit":5,"rationale":"bias"}}}]. Use actual symbols and units.
For serial corrections set target to the input slot. Name the computed NODE as the key inside hybrids.
For submit include integer preview_id and short reason. Cite selected validation RMSE exactly in diagnosis.
"""


def request(prompt, version=3):
    from . import mistral_client as api

    if version not in (3, 4):
        raise api.ServiceError("Wrong request version for optimized ReAct")
    return {
        "model": api.MODEL,
        "reasoning_effort": "high",
        "max_tokens": 8192,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM + (FORMAT_GUIDE if version == 4 else "")},
            {"role": "user", "content": prompt},
        ],
    }


def _halt_grade(required, action, count):
    if not required or not required["missing"] or count != 1:
        return {"failures": ["inappropriate_halt"], "reward": 0.0}
    message = " ".join([*action["diagnosis"], action["reason"]])
    tag = re.escape(required["tag"])
    endpoints = {str(required["target"]), str(required["observed"])}
    for label, key in (("required", "target"), ("observed", "observed")):
        values = [
            NUMBER.search(part) for part in re.split(r"\b" + label + r"\b", action["reason"], flags=re.IGNORECASE)[1:]
        ]
        if not values or any(m and m[0] != str(required[key]) for m in values) or not any(values):
            raise ValueError(f"Cite the exact {label} endpoint next to its label")
    if not re.search(rf"(?<!\w){tag}(?!\w)", message) or not endpoints <= set(NUMBER.findall(message)):
        raise ValueError("Halt must cite the exact channel and both coverage endpoints")
    return {"failures": [], "reward": 1.0, "coverage": required}


def _submission_failures(trace):
    # The shared ranking check expects a zero-based index into the episode ledger.
    rows = [r for event in trace for r in event.get("observation", {}).get("candidates", [])]
    final = trace[-1]["action"]
    index = next((i for i, row in enumerate(rows) if row["preview_id"] == final["preview_id"]), None)
    if index is None or rows[index]["physics"] != "PASS":
        raise ValueError("Submission requires a passing preview")
    return submission_checks(
        [
            {"observation": {"candidates": rows}},
            {"action": {"candidate": f"C{index}"}, "diagnosis": " ".join(final["diagnosis"])},
        ]
    )


def rollout(task, sample, *, model="mistral-5-flash", grader=None, stats=None):
    """Only public prompts cross the sampling boundary. Regrade the complete frozen twin."""
    grader = grader or MachineGrader(task.rubric, manifest_id=task.manifest_id, clean_file=task.clean_file)
    if not grader.public.export["synthetic"] or grader.manifest_id != task.manifest_id:
        raise ValueError("Expected the matching simulated development export")
    required = coverage(grader)
    turns, trace = [], []
    record = {
        "version": VERSION,
        "model": model,
        "manifest_id": task.manifest_id,
        "equipment_id": task.rubric.goal.equipment_id,
        "turns": turns,
        "trace": trace,
        "outcome": "invalid",
    }

    def decide(prompt):
        reply = sample(len(turns), prompt)
        if reply.get("model", model) != model:
            raise ValueError("Unexpected provider model")
        text = reply["text"]
        turns.append({"prompt": prompt, "completion": text, "request_id": reply["request_id"]})
        if reply["finish"] != "stop":
            raise ValueError("Truncated teacher response")
        if model == "mistral-5-flash":
            return json.dumps(
                json.loads(text, object_pairs_hook=unique),
                allow_nan=False,
                separators=(",", ":"),
                ensure_ascii=False,
            )
        return text

    try:
        try:
            bundle = harness.run_agent_from_reader(
                grader.public.task,
                lambda: grader.public,
                planner={"source": "training_rollout", "revision": model},
                runner="optimized",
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
        for turn, event in zip(turns, trace, strict=True):
            if "error" in event.get("observation", {}):
                raise ValueError("Rejected tool call in trajectory")
            action = json.loads(turn["completion"], object_pairs_hook=unique)
            turn["completion"] = json.dumps(
                action, allow_nan=False, separators=(",", ":"), ensure_ascii=False
            )
    except (ValueError, ArithmeticError) as error:
        record["error"] = str(error)[:500]
        return record
    if grade["failures"]:
        grade["reward"] = 0.0
    record.update(grade=grade, outcome="winner" if grade["reward"] > 0 else "loser")
    return record


def collect_one(dest, item, task, attempt, provider):
    from . import mistral_client as api

    folder = dest / "raw" / f"{item['index']:04}" / f"{attempt:03}"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "result.json"
    if path.exists():
        result = json.loads(path.read_text())
        if result["manifest_id"] != task.manifest_id or result["version"] != VERSION:
            raise api.ServiceError("Incompatible optimized ReAct attempt")
        return result["outcome"]
    interrupted = folder / "uncertain.json"
    if interrupted.exists():
        prior = json.loads(interrupted.read_text())
        if prior["manifest_id"] != task.manifest_id:
            raise api.ServiceError("Interrupted request changed manifest")
        return "unavailable" if prior["reason"].startswith("Mistral HTTP 503.") else "uncertain"
    try:
        result = rollout(task, lambda step, prompt: provider(folder, step, prompt), model=api.MODEL)
    except api.ServiceError as exc:
        if not str(exc).startswith(("Uncertain delivery", "Connection to Mistral failed", "Mistral HTTP 5")):
            raise
        # Preserve the full reservation. Never repeat an ambiguously delivered call.
        if not any(
            "reply" not in saved and saved["charge"] > 0
            for saved in (json.loads(f.read_text()) for f in folder.glob("[0-9][0-9].json"))
        ):
            raise
        write(interrupted, {"manifest_id": task.manifest_id, "reason": str(exc)})
        if str(exc).startswith("Mistral HTTP 503."):
            # A fresh attempt may follow a confirmed refusal. Keep the old attempt sealed.
            if provider.stop.wait(min(60, 2 ** (attempt + 1))):
                raise api.ServiceError("Collection paused") from exc
            return "unavailable"
        return "uncertain"
    write(path, result)
    return result["outcome"]


def replay(task, path):
    from . import mistral_client as api

    def sample(step, prompt):
        call = json.loads((path.parent / f"{step:02}.json").read_text())
        response = api.unpack(call["response"])
        if (
            response["model"] != api.MODEL
            or call["prompt"] != prompt
            or call["signature"] != digest(request(prompt, call["request_version"]))
            or call["reply"] != response
        ):
            raise ValueError("Optimized prompt or provider reply changed")
        return response

    checked = rollout(task, sample, model=api.MODEL)
    if checked["outcome"] != "winner" or digest(checked) != digest(json.loads(path.read_text())):
        reason = checked.get("error", "trace or grade changed")
        raise ValueError(f"Optimized trajectory failed independent replay at {path}: {reason}")
    return checked


def main():
    from . import mistral_client as api
    from .episode_data import prepare
    from .workspace_teacher import collect

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("generate", "export", "status"))
    parser.add_argument("--source", type=Path, default=DEFAULT)
    parser.add_argument("--directory", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--limit", type=int, default=COUNT)
    parser.add_argument("--attempts", type=int, default=8)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--budget-usd", type=float, default=35)
    args = parser.parse_args()
    if not (
        1 <= args.limit <= COUNT
        and 1 <= args.attempts <= 16
        and 1 <= args.workers <= 8
        and 0 < args.budget_usd < math.inf
    ):
        parser.error("Invalid case limit, attempts, workers or budget")
    os.umask(0o077)
    dest = args.directory
    progress = dest / "progress.json"
    if args.operation == "status":
        if not progress.is_file():
            parser.exit(1, "No optimized ReAct progress recorded.\n")
        # Progress tracks the current sweep. Completed cases can be ahead of it on resume.
        winners = {}
        for path in dest.glob("raw/*/*/result.json"):
            saved = json.loads(path.read_text())
            if saved["outcome"] == "winner":
                winners[saved["manifest_id"]] = saved["trace"][-1]["action"]["tool"]
        report = {
            "current_sweep": json.loads(progress.read_text()),
            "unique_winners_on_disk": len(winners),
            "builds": sum(tool == "submit" for tool in winners.values()),
            "halts": sum(tool == "halt_with_reason" for tool in winners.values()),
            "release_ready": (dest / "exports/receipt.json").is_file(),
        }
        print(json.dumps(report, indent=2))
        return
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (dest / "writer.lock").open("a") as lock, threadpool_limits(limits=1):
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            items = inventory(args.source)
            config = {
                "version": VERSION,
                "source": sha(args.source / "cases.json"),
                "model": api.MODEL,
                "request": digest(request(HEADER)),
            }
            run = dest / "config.json"
            if run.exists():
                if json.loads(run.read_text()) != config:
                    parser.error("Incompatible collector settings. Choose a new directory.")
            elif (dest / "raw").exists() or args.operation == "export":
                parser.error("No optimized collection config for this archive")
            else:
                write(run, config)
            revision = dest / "teacher-v4.json"
            signature = {"request": digest(request(HEADER, 4))}
            if revision.exists() and json.loads(revision.read_text()) != signature:
                parser.error("Teacher request changed. Use a new revision.")
            if not revision.exists() and args.operation == "generate":
                write(revision, signature)
            output = dest / "exports"
            if output.exists():
                parser.error("A release already exists here")
            if args.operation == "generate":
                collect(
                    args.source,
                    dest,
                    items[: args.limit],
                    args,
                    build_request=request,
                    request_version=4,
                    attempt=collect_one,
                    minimum=1,
                )
                return
            if not progress.exists() or json.loads(progress.read_text())["processed"] != COUNT:
                parser.error("Collect the complete inventory before export")
            prepare(output, source=args.source, archive=dest, profile=VERSION)
        except (BlockingIOError, api.ServiceError) as error:
            parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
