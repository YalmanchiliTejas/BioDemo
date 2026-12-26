"""Bounded decision loop. Only Python retains candidate objects and execution history."""

from concurrent.futures import ThreadPoolExecutor
from statistics import fmean

import numpy as np

from . import inkling
from . import workspace as ws
from .episode_budget import Budget
from .machine import MachinePlan
from .machine_actions import calibration_failures
from .machine_data import collect
from .machine_graph import Program, gaps
from .react import EvidenceHalt
from .residual_analysis import characterize, sample_outputs


class RejectedSubmission(ValueError):
    """Terminal proposal with a completed fit and a documented public violation."""


def residuals(candidate, runs):
    plan = candidate.plan
    names = plan.machine.controls + plan.machine.disturbances
    program = Program(candidate.task.equipment, candidate.task.family, plan)
    samples = sample_outputs(
        plan,
        program,
        runs,
        candidate.fitted,
        {tag: names for tag in plan.machine.outputs},
    )
    report = {}
    for tag, data in samples.items():
        stats = characterize(data, names)
        means = [float(data.residual[idx].mean()) for idx in data.groups()]
        middle = len(means) // 2
        group_variances = [float(np.var(data.residual[idx])) for idx in data.groups()]
        report[tag] = {
            "batch_variance_range": [min(group_variances), max(group_variances)],
            "mean": stats["residual_mean"],
            "variance": stats["residual_variance"],
            "lag1": stats["lag_one"],
            "feature_rank": stats["feature_rank"],
            "batch_mean_shift": fmean(means[middle:]) - fmean(means[:middle])
            if middle
            else None,
            "batch_mean_range": [min(means), max(means)],
            "correlations": {
                k: [v["correlation"], v["squared_correlation"]]
                for k, v in stats["features"].items()
            },
        }
    return report


def hybrid_summary(plan):
    return {
        key: dict(
            **v.model_dump(mode="json", exclude={"rationale"}, exclude_none=True),
            fit="indirect_residual" if v.indirect else "CNLS",
        )
        for key, v in plan.hybrids.items()
    }


def evaluate(job):
    from .harness import build_proposed_machine

    key, parent, plan, export, task, planner, runs = job
    row = {
        "id": key,
        "parent": parent,
        "equations": {k: n.equation for k, n in plan.graph.nodes.items()},
        "proposed": hybrid_summary(plan),
        "selected": {},
        "physics": "FAIL",
        "violations": [],
        "train_rmse": {},
        "val_rmse": {},
        "gap": {},
        "residuals": {},
        "identifiability": {},
        "rejected": {},
        "parameters": {},
        "flags": [],
        "missing_modes": [],
        "physics_fit": "CNLS"
        if any(p.fit_bounds for p in plan.machine.parameters.values())
        else "fixed",
        "architecture": "none",
        "bindings": {k: n.inputs for k, n in plan.graph.nodes.items()},
        "mode_overrides": {
            k: {m: v.model_dump(mode="json") for m, v in n.modes.items()}
            for k, n in plan.graph.nodes.items()
            if n.modes
        },
    }
    try:
        candidate = build_proposed_machine(export, task, plan, planner=planner)
        info = candidate.diagnostics
        policy = info["selection_policy"]
        train = info["training"]["rmse"]
        val = candidate.selection["rmse"]
        failures = calibration_failures(candidate)
        limits = ws.documented_limits(task.equipment)
        for node, correction in candidate.plan.hybrids.items():
            if correction.target:
                law = candidate.plan.graph.nodes[node]
                for mode in (law, *law.modes.values()):
                    symbol = mode.inputs[correction.target]
                    limit = limits.get(symbol)
                    if limit and (
                        correction.limit is None
                        or correction.limit > limit["max_abs_delta"] * (1 + 1e-9)
                    ):
                        failures.append(
                            {
                                "node": node,
                                "parameter": symbol,
                                "limit": correction.limit,
                                **limit,
                            }
                        )
                        break
        rejected = {
            k: d["blocked"]
            or sorted({reason for trial in d["trials"] for reason in trial["rejected"]})
            for k, d in policy["indirect"].items()
            if d["selected"] != d["requested"]
            and d["requested"] != "auto"
            or d["selected"] == "physics"
        }
        if policy.get("direct", {}).get("rejected"):
            rejected["direct"] = policy["direct"]["rejected"]
        updated = row.copy()
        updated.update(
            selected=hybrid_summary(candidate.plan),
            architecture="+".join(
                sorted({h.architecture for h in candidate.plan.hybrids.values()})
            )
            or "none",
            train_rmse=train,
            val_rmse=val,
            gap={k: val[k] - v for k, v in train.items()},
            residuals=residuals(candidate, runs),
            identifiability=info["identifiability"],
            parameters=candidate.fitted.parameters,
            physics="FAIL" if failures else "PASS",
            violations=failures,
            rejected=rejected,
            flags=policy["review_flags"],
            missing_modes=info["missing_validation_modes"],
        )
        ws.compact(updated)
        return updated, candidate
    except (ValueError, ArithmeticError, np.linalg.LinAlgError) as error:
        row.update(physics="FAIL", violations=[str(error)[:240]])
        return row, None


def make_plan(action, equipment, hybrids):
    machine = action.machine
    # Copy fixed ratings only when omitted. Program still checks for attempted substitutions.
    machine = machine.model_copy(
        update={"parameters": dict(equipment.ratings) | machine.parameters}
    )
    retained = {
        k: "Retain the documented mechanism for this comparison."
        for k in gaps(action.graph)
        if k not in hybrids
    }
    return MachinePlan(
        machine=machine,
        tasks=action.tasks,
        graph=action.graph,
        hybrids=hybrids,
        retained=retained,
    )


def run(
    export,
    task,
    *,
    planner,
    sample=None,
    max_steps=None,
    port=30000,
    request=None,
    observe_action=None,
    workers=4,
    record=None,
    budget=None,
    solver_pool=None,
):
    from .harness import MachineTask, prompt

    if not isinstance(task, MachineTask):
        raise TypeError("Workspace requires a machine task")
    prompt(export, task)  # Verify the development export and split.
    if sample is not None and (
        request is not None
        or planner.get("source") not in ("training_rollout", "checkpoint_evaluation")
    ):
        raise ValueError("Use a trusted rollout or evaluation sampler")
    limit = 6 if max_steps is None else max_steps
    budget = budget or Budget(max_iters=limit)
    if budget.max_iters != limit or budget.max_fits != ws.MAX_CANDIDATES:
        raise ValueError("Workspace and budget limits disagree")
    if not 1 <= limit <= 32 or not 1 <= workers <= ws.MAX_BATCH:
        raise ValueError("Invalid decision or concurrency budget")
    public = ws.evidence(export, task)
    runs = None
    rows, plans, fitted, trace = [], {}, {}, []
    focus, catalog = None, False
    for step in range(limit):
        text = (
            ws.refinement(
                public, rows, plans, focus, catalog, limit - step, budget=budget
            )
            if rows
            else ws.formulation(public)
        )
        response = (
            sample(text)
            if sample is not None
            else inkling.complete(
                text, port=port, request=request, limit=4096, workspace=True, **planner
            )
        )
        diagnosis, action = ws.parse(response, text)
        if isinstance(action, (ws.Submit, ws.Halt, ws.View)):
            budget.charge()
        if observe_action:
            observe_action(action.op)
        entry = {"diagnosis": diagnosis, "action": action.model_dump(mode="json")}
        trace.append(entry)
        if isinstance(action, ws.Halt):
            if record:
                record(entry)
            raise EvidenceHalt(action.reason, trace)
        if isinstance(action, ws.Submit):
            key = action.candidate
            if record:
                record(entry)
            if key not in fitted:
                raise ValueError(
                    "Submission requires an existing physically valid candidate"
                )
            if rows[int(key[1:])]["physics"] != "PASS":
                raise RejectedSubmission(
                    "Submission failed public physical constraints"
                )
            return fitted[key], trace

        parent = getattr(action, "base", None)
        if parent is not None and parent not in plans:
            raise ValueError("Unknown base candidate")
        if isinstance(action, ws.View):
            focus, catalog = parent, True
            entry["observation"] = {"catalog": True, "base": parent}
        else:
            if isinstance(action, ws.Batch):
                if parent not in fitted:
                    raise ValueError("Revise invalid physics before fitting")
                proposals = [
                    make_plan(plans[parent], task.equipment, v.hybrids)
                    for v in action.candidates
                ]
            else:
                proposals = [make_plan(action, task.equipment, {})]
            budget.charge([hybrid_summary(plan) for plan in proposals])
            if len(rows) + len(proposals) > ws.MAX_CANDIDATES:
                raise ValueError("Ledger full. Submit or halt.")
            if runs is None:
                runs = collect(export, task, task.train).series
            jobs = [
                (f"C{len(rows) + i}", parent, plan, export, task, planner, runs)
                for i, plan in enumerate(proposals)
            ]
            # Each fit gets an independent compiler, solver and fitter. Commit in input order.
            if solver_pool is not None:
                results = solver_pool.solve(jobs)
            elif len(jobs) == 1:
                results = [evaluate(jobs[0])]
            else:
                with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
                    results = list(pool.map(evaluate, jobs))
            for plan, (row, candidate) in zip(proposals, results, strict=True):
                key = row["id"]
                plans[key] = plan
                rows.append(row)
                if candidate is not None:
                    fitted[key] = candidate
            focus = parent if isinstance(action, ws.Batch) else key
            catalog = isinstance(action, ws.Revision) or focus not in fitted
            entry["observation"] = {"candidates": [r for r, _ in results]}
        if record:
            record(entry)
    raise ValueError("Decision budget exhausted")
