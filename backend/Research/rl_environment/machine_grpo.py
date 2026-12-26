"""Trusted whole-machine practice grader. The sampler receives only public ReAct prompts."""
from dataclasses import replace
import json
from math import isfinite
from typing import Annotated

import numpy as np
from pydantic import Field, FiniteFloat, model_validator
from sievance_calibration.data import Contract, Identifier, digest, require_disjoint

from ..digital_twin_agent import harness
from ..digital_twin_agent.react import EvidenceHalt
from ..digital_twin_agent.dynamics import _predict, _start, score_machine
from ..digital_twin_agent.machine import MachinePlan
from ..digital_twin_agent.structure import StructureKey, describe_structure, unlabeled
from ..digital_twin_agent.machine_data import collect
from ..digital_twin_agent.machine_graph import Program
from ..digital_twin_agent.model_selection import MIN_VALIDATION, _subset
from .grpo import EquipmentSplit, gated_reward, normalize_group

Fraction = Annotated[FiniteFloat, Field(ge=0, lt=1)]


class PhysicalRule(Contract):
    """Evaluator-owned envelope on predicted values, inputs and finite difference rates."""
    name: Identifier
    terms: dict[Identifier, FiniteFloat] = Field(default_factory=dict)
    rates: dict[Identifier, FiniteFloat] = Field(default_factory=dict)
    lower: FiniteFloat
    upper: FiniteFloat
    # Optional intervention on controls, in the equipment's original units.
    set_controls: dict[Identifier, FiniteFloat] = Field(default_factory=dict)

    def check(self, equipment):
        channels = equipment.channels
        keys = self.terms.keys() | self.rates.keys()
        if (not keys <= channels.keys() or self.lower > self.upper
                or any(v == 0 for v in (*self.terms.values(), *self.rates.values()))
                or not any(channels[k].role == "output" for k in keys)):
            raise ValueError(f"Invalid physical rule {self.name}.")
        for key, value in self.set_controls.items():
            channel = channels.get(key)
            if (not channel or channel.role != "control" or not channel.bounds
                    or not channel.bounds[0] <= value <= channel.bounds[1]):
                raise ValueError("Intervene only on bounded controls within their limits.")

    def holds(self, run, predictions):
        values = run.values | predictions
        for i in range(int(bool(self.rates)), len(run.times)):
            value = sum(c * values[k][i] for k, c in self.terms.items())
            if self.rates:
                dt = run.times[i] - run.times[i-1]
                value += sum(c * (values[k][i] - values[k][i-1]) / dt for k, c in self.rates.items())
            if not isfinite(value) or not self.lower <= value <= self.upper:
                return False
        return True


class Rubric(Contract):
    goal: harness.MachineGoal
    partitions: EquipmentSplit
    archetype: Identifier
    reference: MachinePlan
    structure: StructureKey | None = None
    practice_batches: int = Field(default=1, ge=1, strict=True)
    margin: Fraction = .01
    ablation_gain: Fraction = .005
    regression_tolerance: Fraction = .005
    require_hybrid: bool = False
    rules: tuple[PhysicalRule, ...] = Field(min_length=1)

    def answer_key(self):
        if self.structure is not None:
            return self.structure
        # Older benchmark fixtures already have trusted roles and a complete reference graph.
        channels = self.goal.equipment.channels
        if any(not c.role or c.role == "output" and c.tolerance is None for c in channels.values()):
            raise ValueError("Supply a private structure key with every output tolerance.")
        return StructureKey(equipment_id=self.goal.equipment_id, equipment_revision=self.goal.equipment_revision,
                            submodels=describe_structure(self.reference),
                            tolerances={k: c.tolerance for k, c in channels.items() if c.role == "output"})

    @model_validator(mode="after")
    def validate_scope(self):
        if self.goal.equipment_id not in self.partitions.train:
            raise ValueError("Training cannot use held-out equipment.")
        key = self.answer_key()
        equipment = key.checked_equipment(self.goal)
        if not key.compare(self.reference)["passed"]:
            raise ValueError("Reference and expected machine structure disagree.")
        if len({rule.name for rule in self.rules}) != len(self.rules):
            raise ValueError("Duplicate rule name.")
        covered = set()
        for rule in self.rules:
            rule.check(equipment)
            covered.update(rule.terms)
            covered.update(rule.rates)
        if any(c.role == "output" and k not in covered for k, c in equipment.channels.items()):
            raise ValueError("Supply an independent check covering each output.")
        return self


def _partition(data, count):
    """Reserve the newest development batches before any preview. Never open final_test."""
    task, export = data.task, data.export
    visible, hidden = task.selection[:-count], task.selection[-count:]
    if len(visible) < MIN_VALIDATION:
        raise ValueError("Leave at least three validation batches after reserving practice.")
    practice = collect(export, task, hidden)
    public = collect(export, task, task.train + visible)
    groups = [("public", public.evidence), ("practice", practice.evidence)]
    if "fault_challenge" in export:
        cases = export["fault_challenge"]
        faults = collect(cases, task, tuple(s["batch_id"] for s in cases["segments"]))
        groups.append(("challenge", faults.evidence))
    require_disjoint(*groups)
    if public.end >= practice.start:
        raise ValueError("Practice runs must follow the entire visible cohort.")
    ids = set(task.train + visible)
    view = {k: export[k] for k in ("schema", "ready", "synthetic", "sources", "physics_screen",
                                    "site_id", "evidence_scope", "fault_challenge") if k in export}
    for key in ("observations", "segments"):
        view[key] = [row for row in export[key] if row["batch_id"] in ids]
    view["counts"] = {"observations": len(view["observations"])}
    subset = task.model_copy(update={"selection": visible})
    return harness.PreparedDataset(digest(view), view, subset), practice


def _metrics(candidate, runs, tolerances):
    program = Program(candidate.task.equipment, candidate.task.family, candidate.plan)
    if candidate.plan.machine.outputs.keys() != tolerances.keys():
        raise ValueError("Missing or extra scored output.")
    # A single bad batch or mode cannot disappear in a pooled average.
    errors = dict.fromkeys(tolerances, 0.)
    for run in runs:
        score = score_machine(candidate.plan, program, [run], candidate.fitted)
        for mode in (score, *score["by_mode"].values()):
            for tag, scale in tolerances.items():
                errors[tag] = max(errors[tag], mode["rmse"][tag] / scale)
    if not all(isfinite(e) for e in errors.values()):
        raise ValueError("Invalid normalized error.")
    return errors


def _check_rules(candidate, runs, rules):
    program = Program(candidate.task.equipment, candidate.task.family, candidate.plan)
    failed = set()
    for run in runs:
        for rule in rules:
            controls = {k: (v,) * len(run.times) for k, v in rule.set_controls.items()}
            probe = replace(run, values=run.values | controls)
            predicted = _predict(candidate.plan, program, probe, candidate.fitted)
            if not rule.holds(probe, predicted):
                failed.add("physics/" + rule.name)
    return sorted(failed)


class MachineGrader:
    """One fixed manifest, practice cohort, baseline fit and scoring policy per task."""

    def __init__(self, rubric, *, manifest_id, clean_file):
        self.rubric = Rubric.model_validate(rubric).model_copy(deep=True)
        self.key = self.rubric.answer_key()
        goal = self.rubric.goal.model_copy(update={"equipment": unlabeled(self.rubric.goal.equipment)})
        self.manifest_id = manifest_id
        source = harness.get_training_validation_test_data(goal, manifest_id=manifest_id, clean_file=clean_file)
        self.public, self.practice = _partition(source, self.rubric.practice_batches)
        self.tolerances = self.key.tolerances
        self.reference = self._build(self.rubric.reference)
        self.task_id = digest(dict(version=2, manifest=manifest_id, rubric=self.rubric.model_dump(mode="json")))
        self._check_coverage(self.reference)
        errors = _metrics(self.reference, self.practice.series, self.tolerances)
        self.faults = []
        if "fault_challenge" in self.public.export:
            cases = self.public.export["fault_challenge"]
            self.faults = collect(cases, self.public.task, tuple(s["batch_id"] for s in cases["segments"])).series
        self.visible_faults = self._visible_faults(self.reference)
        self.reference_errors = errors
        self.floor = 1 / (1 + max(errors.values()))
        gated_reward(1., self.floor, margin=self.rubric.margin, failures=[])

    def _build(self, plan):
        return harness.build_proposed_machine(self.public.export, self.public.task, plan,
                                              planner={"source": "evaluator"})

    def _check_coverage(self, candidate):
        if (candidate.task != self.public.task or candidate.development_end >= self.practice.start
                or set(candidate.plan.machine.outputs) != self.tolerances.keys()
                or candidate.diagnostics["missing_validation_modes"]
                or harness._covered_modes(candidate.plan, self.practice.series) != set(candidate.task.equipment.modes)):
            raise ValueError("Inconsistent task, timestamps, outputs or modes.")
        for tag in self.tolerances:
            if _start(candidate.plan.machine, tag) != _start(self.reference.plan.machine, tag):
                raise ValueError("Candidate changed the evaluator's initialization mask.")

    def _visible_faults(self, candidate):
        program = Program(candidate.task.equipment, candidate.task.family, candidate.plan)
        visible = set()
        for run in self.faults:
            scores = score_machine(candidate.plan, program, [run], candidate.fitted)
            for mode, values in {None: scores, **scores["by_mode"]}.items():
                for tag, error in values["rmse"].items():
                    if error > self.tolerances[tag]:
                        visible.add((run.batch_id, mode, tag))
        return visible

    def _ablate(self, candidate, errors):
        """A term must improve the same output against masking and a development-only refit."""
        plan = candidate.plan
        runs = self.practice.series
        evidence = {}
        for key in plan.hybrids:
            keep = {k: v for k, v in plan.hybrids.items() if k != key}
            reduced = _subset(plan, keep)
            params = candidate.fitted.model_copy(update={
                "corrections": {k: v for k, v in candidate.fitted.corrections.items() if k != key}})
            masked = candidate.model_copy(update={"plan": reduced, "fitted": params})
            variants = {"masked": masked, "refitted": self._build(reduced)}
            gains = {}
            for name, variant in variants.items():
                without = _metrics(variant, runs, self.tolerances)
                gains[name] = {tag: without[tag] - e for tag, e in errors.items()}
            evidence[key] = gains
        return evidence

    def _grade(self, bundle):
        candidate = bundle.intact().candidate
        structure = self.key.compare(candidate.plan)
        if not structure["passed"]:
            return dict(candidate_id=bundle.candidate_id, structure=structure, reward=0.,
                        failures=["structure/" + k for k, ok in structure["groups"].items() if not ok])
        self._check_coverage(candidate)
        errors = _metrics(candidate, self.practice.series, self.tolerances)
        quality = 1 / (1 + max(errors.values()))
        failures = ["tolerance/" + k for k, e in errors.items() if e > 1.]
        failures.extend("regression/" + tag for tag, error in errors.items()
                        if error > self.reference_errors[tag] + self.rubric.regression_tolerance)
        failures.extend(_check_rules(candidate, self.practice.series, self.rubric.rules))
        if self.visible_faults - self._visible_faults(candidate):
            failures.append("masked_reference_fault")
        if self.rubric.require_hybrid and not candidate.plan.hybrids:
            failures.append("hybrid_required")
        if quality <= self.floor + self.rubric.margin:
            failures.append("reference_floor")
        ablations = {}
        if not failures:
            ablations = self._ablate(candidate, errors)
            for key, gains in ablations.items():
                if not any(min(g[tag] for g in gains.values()) > self.rubric.ablation_gain for tag in errors):
                    failures.append("unproven_correction/" + key)
        reward = gated_reward(quality, self.floor, margin=self.rubric.margin, failures=failures)
        return dict(candidate_id=bundle.candidate_id, structure=structure, quality=quality, errors=errors,
                    ablations=ablations, failures=failures, reward=reward)

    def run_group(self, samplers, *, revision, max_steps=24, log=None, observe_action=None):
        """Collect the whole group before grading. Each trusted sampler takes prompt -> JSON text."""
        samplers = tuple(samplers)
        if len(samplers) < 2 or not revision.strip() or not 1 <= max_steps <= 32:
            raise ValueError("Supply one revision, a valid step budget and at least two rollouts.")
        planner = dict(source="training_rollout", revision=revision)
        results = []
        for sampler in samplers:
            def sample(prompt):
                try:
                    return sampler(prompt)
                except Exception as error:
                    raise RuntimeError("Sampler failed. Discard this incomplete group.") from error

            try:
                bundle = harness.run_agent_from_reader(self.public.task, lambda: self.public, planner=planner,
                                                       sample=sample, max_steps=max_steps, observe_action=observe_action)
            except EvidenceHalt:
                results.append("halt_with_reason")
            except (ValueError, ArithmeticError, np.linalg.LinAlgError):
                results.append(None)
            else:
                results.append(bundle)
        grades = []
        for bundle in results:
            if bundle is None or isinstance(bundle, str):
                grades.append(dict(failures=[bundle or "no_submission"], reward=0.))
                continue
            try:
                grade = self._grade(bundle)
            except (ValueError, ArithmeticError, np.linalg.LinAlgError):
                grade = dict(candidate_id=bundle.candidate_id, failures=["invalid_replay"], reward=0.)
            trace = bundle.candidate.planner["actions"]
            grade["steps"] = len(trace)
            grade["invalid_actions"] = sum("error" in row.get("observation", {}) for row in trace)
            if grade["invalid_actions"]:
                grade["failures"].append("invalid_action")
                grade["reward"] = 0.
            grades.append(grade)
        goal = self.rubric.goal
        group = dict(task_id=self.task_id, manifest_id=self.manifest_id, revision=revision,
                     equipment_id=goal.equipment_id, family=goal.family, archetype=self.rubric.archetype,
                     practice_batches=len(self.practice.series), fault_challenges=len(self.faults),
                     reference_alerts=len(self.visible_faults), margin=self.rubric.margin,
                     reference_errors=self.reference_errors.copy(), max_steps=max_steps,
                     floor=self.floor, rollouts=grades, **normalize_group([g["reward"] for g in grades]))
        if log is not None:
            log.write(json.dumps(group, allow_nan=False) + "\n")
            log.flush()
        return group
