"""Shared private episode verification. No API, credentials or training dependencies."""

import math
import re

from ..digital_twin_agent import harness
from ..digital_twin_agent import workspace as ws
from ..digital_twin_agent.machine_data import profile_signals
from ..digital_twin_agent.react import EvidenceHalt
from ..digital_twin_agent.workspace_runner import RejectedSubmission
from ..rl_environment.machine_grpo import MachineGrader


def coverage(grader):
    task = grader.public.task
    match = re.match(
        r"Required (minimum|maximum) for (\w+) is ([-+.\deE]+)\. If", task.decision
    )
    if not match:
        return None
    side, tag, value = match.groups()
    endpoint = profile_signals(grader.public.export, task)[tag][side[:3]]
    target = float(value)
    missing = target < endpoint if side == "minimum" else target > endpoint
    return {"missing": missing, "tag": tag, "target": target, "observed": endpoint}


def submission_checks(trace):
    ledger = [
        row
        for step in trace
        for row in step.get("observation", {}).get("candidates", [])
    ]
    last = trace[-1]
    best = ledger[int(last["action"]["candidate"][1:])]
    cites = set(ws.NUMBER.findall(last["diagnosis"]))
    if not any(str(v) in cites for v in best["val_rmse"].values()):
        return ["uncited_validation"]
    for row in ledger:
        if (
            row["physics"] != "PASS"
            or row["val_rmse"].keys() != best["val_rmse"].keys()
        ):
            continue
        pairs = [(row["val_rmse"][k], v) for k, v in best["val_rmse"].items()]
        if all(
            a < b and not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-10)
            for a, b in pairs
        ):
            return ["dominated_validation"]
        if (
            best["selected"]
            and not row["selected"]
            and all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-10) for a, b in pairs)
        ):
            return ["unnecessary_complexity"]
    return []


def rollout(
    task, sample, *, model="mistral-5-flash", grader=None, budget=None, solver_pool=None
):
    grader = grader or MachineGrader(
        task.rubric, manifest_id=task.manifest_id, clean_file=task.clean_file
    )
    if not grader.public.export["synthetic"]:
        raise ValueError("Only simulated cases are authorized for teacher collection")
    required = coverage(grader)
    turns, trace = [], []
    result = {
        "version": ws.VERSION,
        "model": model,
        "manifest_id": task.manifest_id,
        "equipment_id": task.rubric.goal.equipment_id,
        "turns": turns,
        "trace": trace,
        "outcome": "invalid",
    }

    def decide(prompt):
        reply = sample(len(turns), prompt)
        turns.append(
            {
                "prompt": reply.get("recorded_prompt", prompt),
                "completion": reply["text"],
                "request_id": reply["request_id"],
            }
        )
        if reply["finish"] != "stop":
            raise ValueError("Truncated teacher output")
        return reply["text"]

    try:
        bundle = harness.run_agent_from_reader(
            grader.public.task,
            lambda: grader.public,
            runner="workspace",
            planner={"source": "training_rollout", "revision": model},
            sample=decide,
            record=trace.append,
            budget=budget,
            solver_pool=solver_pool,
        )
    except RejectedSubmission:
        if "uncited_validation" in submission_checks(trace):
            result["error"] = "Submission must cite an exact selected validation RMSE"
            return result
        grade = {"failures": ["physical_constraints"], "reward": 0.0}
    except EvidenceHalt:
        message = trace[-1]["diagnosis"] + " " + trace[-1]["action"]["reason"]
        if required and required["missing"] and len(turns) == 1:
            numbers = set(ws.NUMBER.findall(message))
            if (
                required["tag"] not in message
                or not {str(required["target"]), str(required["observed"])} <= numbers
            ):
                result["error"] = "Unsubstantiated coverage decision"
                return result
            grade = {"failures": [], "reward": 1.0, "coverage": required}
        else:
            grade = {"failures": ["inappropriate_halt"], "reward": 0.0}
    except (ValueError, ArithmeticError) as error:
        result["error"] = str(error)[:500]
        return result
    else:
        try:
            grade = grader._grade(bundle)
        except (ValueError, ArithmeticError) as error:
            result["error"] = str(error)[:500]
            return result
        if required and required["missing"]:
            grade["failures"].append("missing_required_halt")
        grade["failures"].extend(submission_checks(trace))
        if "uncited_validation" in grade["failures"]:
            result["error"] = "Submission must cite an exact selected validation RMSE"
            return result
        if grade["failures"]:
            grade["reward"] = 0.0
    result.update(
        grade=grade,
        outcome="winner" if not grade["failures"] and grade["reward"] > 0 else "loser",
    )
    return result
