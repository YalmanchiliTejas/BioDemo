"""Per-episode, development-only draft diagnostics and parallel ReAct previews."""

import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
from pydantic import ValidationError
from sievance_calibration.data import digest

from .harness import build_proposed_machine
from .machine import MachinePlan
from .machine_actions import MachineActions, calibration_failures, preview_task
from .machine_data import collect, profile_signals
from .machine_graph import gaps
from .model_selection import PhysicsBaseline
from .optimized_protocol import Design
from .structure import unlabeled
from .workspace_runner import hybrid_summary, residuals

_FIELDS = {"machine", "tasks", "graph"}
_REJECT = (ValueError, ArithmeticError, np.linalg.LinAlgError)


def documented_limits(equipment):
    """Public synthetic bench ratings, expressed as absolute changes."""
    limits = {}
    for source, text in equipment.documents.items():
        for name in re.findall(
            r"Effective\s+(\w+)\s+can vary within\s+(?:ten percent|10\s*%)\s+of nominal\b",
            text,
            flags=re.IGNORECASE,
        ):
            if name in equipment.ratings:
                rating = equipment.ratings[name]
                limits[name] = {
                    "max_abs_delta": abs(rating.value) * 0.1,
                    "unit": rating.unit,
                    "source": source,
                }
    for name, limit in equipment.serial_limits.items():
        rating = equipment.ratings[name]
        if name not in limits or limit < limits[name]["max_abs_delta"]:
            limits[name] = {"max_abs_delta": limit, "unit": rating.unit, "source": rating.source}
    return limits


def _merge(original, patch):
    """JSON Merge Patch. Replace arrays, remove keys with null, and keep older drafts intact."""
    if not isinstance(patch, dict):
        return deepcopy(patch)
    result = dict(original) if isinstance(original, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = _merge(result.get(key), value)
    return result


def _failure(exc):
    if isinstance(exc, ValidationError):
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        return [".".join(map(str, err["loc"]))[:100] + " " + err["type"] for err in errors[:4]]
    return [" ".join(str(exc).split())[:240]]


def _rating_inputs(graph, name):
    pending, visited = [name], set()
    while pending:
        symbol = pending.pop()
        if symbol in visited:
            continue
        visited.add(symbol)
        yield symbol
        if symbol in graph.nodes:
            node = graph.nodes[symbol]
            for law in (node, *node.modes.values()):
                if law.equation == "identity":
                    pending.append(law.inputs["value"])


def _limits(plan, limits):
    for key, hybrid in plan.hybrids.items():
        if hybrid.target:
            node = plan.graph.nodes[key]
            for law in (node, *node.modes.values()):
                for symbol in _rating_inputs(plan.graph, law.inputs.get(hybrid.target)):
                    if symbol not in limits:
                        continue
                    bound = limits[symbol]
                    if hybrid.limit is None or hybrid.limit > bound["max_abs_delta"] * (1 + 1e-9):
                        raise ValueError(
                            f"{key} exceeds documented {symbol} max_abs_delta "
                            f"{bound['max_abs_delta']} {bound['unit']} from {bound['source']}."
                        )


def _score(candidate):
    info = candidate.diagnostics
    policy = info["selection_policy"]
    train, val = info["training"]["rmse"], candidate.selection["rmse"]
    violations = calibration_failures(candidate)
    reasons = {}
    if policy.get("direct", {}).get("rejected"):
        reasons["direct"] = policy["direct"]["rejected"]
    for key, detail in policy["indirect"].items():
        if detail["selected"] == "physics" or (
            detail["requested"] != "auto" and detail["requested"] != detail["selected"]
        ):
            reasons[key] = detail["blocked"] or sorted({r for t in detail["trials"] for r in t["rejected"]})
    return {
        "physics": "FAIL" if violations else "PASS",
        "violations": violations,
        "selected": hybrid_summary(candidate.plan),
        "rejected": reasons,
        "train_rmse": train,
        "val_rmse": val,
        "gap": {tag: val[tag] - err for tag, err in train.items()},
        "flags": policy["review_flags"],
        "missing_modes": info["missing_validation_modes"],
    }


class Engine:
    """The coordinator owns IDs and caches. Workers only read checked immutable drafts."""

    def __init__(self, export, task, planner, workers=4, *, profiles=None):
        if type(workers) is not int or not 1 <= workers <= 4:
            raise ValueError("Use one to four preview workers.")
        self.export, self.task, self.planner, self.workers = export, task, planner, workers
        self.public = task.model_copy(update={"equipment": unlabeled(task.equipment)})
        self.limits = documented_limits(self.public.equipment)
        self.profiles = profiles if profiles is not None else profile_signals(export, self.public)
        self.train = collect(export, self.public, task.train).series
        self.drafts = {}
        self.passing = {}
        self.previews = {}
        self.rows = {}
        self.cache_hits = 0
        self._checks = {}
        self._scores = {}

    def execute(self, action):
        tool = action["tool"]
        if tool == "preview_batch":
            return self._batch(action["base"], action["candidates"])
        if tool == "propose_physics":
            raw = deepcopy({k: v for k, v in action.items() if k not in {"tool", "diagnosis"}})
        elif tool == "patch_physics":
            base, patch = action["base"], action["patch"]
            if base not in self.drafts or not isinstance(patch, dict) or not patch or patch.keys() - _FIELDS:
                raise ValueError("Patch machine, tasks or graph on an existing draft.")
            raw = _merge(self.drafts[base], patch)
        else:
            raise ValueError("Unknown modeling tool.")
        draft_id = f"D{len(self.drafts)}"
        self.drafts[draft_id] = raw
        key = digest(raw)
        hit = key in self._checks
        if hit:
            self.cache_hits += 1
        else:
            try:
                self._checks[key] = self._check(raw)
            except _REJECT as error:
                self._checks[key] = (
                    None,
                    {
                        "physics": "FAIL",
                        "violations": _failure(error),
                        "lessons": ["Patch the failed draft before preview."],
                    },
                )
        baseline, observation = self._checks[key]
        if baseline is not None:
            self.passing[draft_id] = baseline
        return dict(draft_id=draft_id, cache_hits=int(hit), **deepcopy(observation))

    def _check(self, raw):
        if raw.keys() - _FIELDS:
            raise ValueError("Physics drafts contain only machine, tasks and graph.")
        plan = MachinePlan.model_validate(raw)
        machine = plan.machine.model_copy(
            update={"parameters": dict(self.public.equipment.ratings) | plan.machine.parameters}
        )
        plan = plan.model_copy(update={"machine": machine})
        scoped = preview_task(self.public, self.export, plan)
        scales = {tag: scoped.equipment.channels[tag].tolerance for tag in machine.outputs}
        baseline = PhysicsBaseline(plan, scoped.equipment, self.task.family, self.train, scales)
        report = baseline.program.report
        nominal = plan.model_copy(update={"retained": {k: "Nominal baseline" for k in gaps(plan.graph)}})
        provisional = SimpleNamespace(plan=nominal, fitted=baseline.fitted, task=self.public)
        violations = calibration_failures(provisional)
        info = baseline.diagnostics
        rmse = info["training"]["rmse"]
        checks = MachineActions(self.export, self.public, None)
        checks.machine, checks.tasks, checks.graph = machine, plan.tasks, plan.graph
        lessons = []
        if violations:
            lessons.append("Baseline failed documented calibration. Revise the physics.")
        if info["identifiability"].get("at_bound"):
            lessons.append("Fitted parameter at a bound. Check parameterization.")
        row = {
            "physics": "FAIL" if violations else "PASS",
            "violations": violations,
            "equations": {k: n.equation for k, n in plan.graph.nodes.items()},
            "unused_symbols": report["unused_symbols"],
            "gaps": sorted(report["gaps"]),
            "varying_inputs": [
                k for k in machine.controls + machine.disturbances if self.profiles[k]["distinct_values"] > 1
            ],
            "train_rmse": rmse,
            "above_training_scale": [k for k in rmse if rmse[k] > scales[k]],
            "identifiability": info["identifiability"],
            "observability": info["observability"],
            "residuals": residuals(provisional, self.train),
            "lobo_summary": checks.action({"tool": "lobo_summary"}),
            "lessons": lessons,
        }
        return (None if violations else baseline), row

    def _preview(self, baseline, option):
        try:
            if not isinstance(option, dict) or option.keys() - {"hybrids", "retained"}:
                raise ValueError("Each candidate accepts only hybrids and retained.")
            plan = MachinePlan.model_validate(baseline.plan.model_dump() | option)
            reasons = {
                k: "Retain the documented mechanism." for k in gaps(plan.graph) if k not in plan.hybrids
            }
            plan = plan.model_copy(update={"retained": reasons | plan.retained})

            def evaluate(_):
                return build_proposed_machine(
                    self.export, self.public, plan, planner=self.planner, physics_baseline=baseline
                )

            tools = MachineActions(self.export, self.public, evaluate)
            tools.plan = plan
            tools.action({"tool": "assemble_twin"})
            _limits(plan, self.limits)
            candidate = tools()
            row = _score(candidate)
            if row["physics"] == "FAIL":
                return row, None
            return row, candidate.model_copy(update={"task": self.task})
        except _REJECT as error:
            return {
                "physics": "FAIL",
                "violations": _failure(error),
                "selected": {},
                "train_rmse": {},
                "val_rmse": {},
            }, None

    def _batch(self, base, candidates):
        if base not in self.passing:
            raise ValueError("Preview requires a passing physics draft.")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 4:
            raise ValueError("Preview one to four candidates.")
        baseline = self.passing[base]
        physics_id = digest(baseline.plan.model_dump(mode="json"))
        keys = []
        for option in candidates:
            try:
                # Canonicalize defaults before deduplication, but retain authored
                # reasons in the key so the frozen plan always matches the trace.
                design = Design.model_validate(option).model_dump(mode="json")
            except ValidationError:
                design = option
            keys.append(digest([physics_id, design]))
        pending = {k: option for k, option in zip(keys, candidates, strict=True) if k not in self._scores}
        hits = len(keys) - len(pending)
        self.cache_hits += hits
        if pending:
            with ThreadPoolExecutor(max_workers=min(self.workers, len(pending))) as pool:
                jobs = {
                    k: pool.submit(copy_context().run, self._preview, baseline, option)
                    for k, option in pending.items()
                }
                self._scores.update({k: job.result() for k, job in jobs.items()})
        rows, lessons = [], []
        for key in keys:
            score, candidate = self._scores[key]
            pid = len(self.rows) + 1
            row = dict(preview_id=pid, **deepcopy(score))
            self.rows[pid] = row
            if candidate is not None:
                self.previews[pid] = candidate
            else:
                lessons.append(f"Preview {pid} failed. Do not submit.")
            if row.get("rejected"):
                lessons.append(f"Preview {pid} dropped corrections. Check selected learners.")
            rows.append(row)
        return {"base": base, "candidates": deepcopy(rows), "cache_hits": hits, "lessons": lessons}
