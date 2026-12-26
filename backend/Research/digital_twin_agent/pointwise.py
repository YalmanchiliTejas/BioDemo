"""Compare catalog outputs with aligned measurements on disjoint whole runs."""

from collections import defaultdict
from datetime import datetime
from math import isfinite, sqrt
from statistics import fmean

import numpy as np
from pydantic import AwareDatetime, FiniteFloat, TypeAdapter
from sievance_calibration.data import BatchEvidence, Contract, Identifier, Origin, SourceCell, digest
from sievance_calibration.hybrid import Delta, Design, fit_delta

from .equipment import LAWS
from .registry import equations_for

_SCALES = {("L/min", "m^3/s"): 1/60000, ("rpm", "1/s"): 1/60}


class EquationPlan(Contract):
    equation: Identifier
    inputs: dict[Identifier, Identifier]


class DesignedEquation(EquationPlan):
    design: Design


class Replay(Contract):
    evidence: tuple[BatchEvidence, ...]
    start: datetime
    end: datetime
    mean_batch_rmse: float


class DesignedReplay(Replay):
    delta: Delta | None
    physics_rmse: FiniteFloat
    max_abs_delta: FiniteFloat
    signed_bias: FiniteFloat
    worst_batch_rmse: FiniteFloat
    channel_ranges: dict[str, tuple[FiniteFloat, FiniteFloat]]
    conversions: dict[str, tuple[str, str]]


class EquipmentReplay(Replay):
    physics_rmse: FiniteFloat
    offset: FiniteFloat
    offset_rmse: FiniteFloat
    channel_ranges: dict[str, tuple[FiniteFloat, FiniteFloat]]
    conversions: dict[str, tuple[str, str]]


def _compare(residuals, evidence, stage, limit, offset):
    def error(bias):
        return fmean(sqrt(fmean((value - bias)**2 for value in batch)) for batch in residuals)

    baseline = error(0)
    if stage == "training":
        offset = max(-limit, min(limit, fmean(map(fmean, residuals))))
    corrected = error(offset)
    if stage == "selection" and corrected >= baseline:
        offset = 0.0
    return EquipmentReplay(**evidence, mean_batch_rmse=corrected if offset else baseline,
                           physics_rmse=baseline, offset=offset, offset_rmse=corrected)


def _designed_score(task, plan, equation, constants, groups, summary, stage, delta):
    design = plan.design
    if design.architecture != "physics":
        if design.feature not in plan.inputs or (design.target and design.target not in plan.inputs):
            raise ValueError("Use measured equation arguments as feature and serial target. Fixed ratings stay fixed.")
        expected = equation.inputs[design.target] if design.target else equation.output
        if design.unit != expected:
            raise ValueError(f"Correction must use {expected}.")
        if task.use == "equipment_replay" and design.architecture == "parallel":
            if design.limit is None or design.limit > task.max_offset:
                raise ValueError("Respect the task's maximum output offset with a bounded parallel correction.")
    samples = [s for group in groups for s in group]
    sizes = [len(group) for group in groups]
    observed = np.array([s[1] for s in samples])
    prior = np.array([s[2] for s in samples])

    def errors(changes):
        if design.target is None:
            return prior + changes - observed
        predicted = []
        for (values, _, _), change in zip(samples, changes, strict=True):
            adjusted = values | {design.target: values[design.target] + float(change)}
            predicted.append(equation.evaluate(**adjusted, **constants))
        return np.asarray(predicted) - observed

    changes = np.zeros(len(samples))
    if design.architecture != "physics":
        feature = [s[0][design.feature] for s in samples]
        if stage == "training":
            weights = np.repeat(1 / np.sqrt(sizes), sizes)
            delta = fit_delta(design, feature, lambda d: weights * errors(d))
        if delta is None:
            raise ValueError("Missing frozen training correction.")
        changes = np.array([delta.predict(x, design) for x in feature])
    elif delta is not None:
        raise ValueError("Physics-only replay cannot apply a correction.")

    def batch_errors(residual):
        return [float(np.sqrt(np.mean(batch ** 2))) for batch in np.split(residual, np.cumsum(sizes)[:-1])]

    residual = errors(changes)
    scores = batch_errors(residual)
    return DesignedReplay(**summary, delta=delta, mean_batch_rmse=fmean(scores), worst_batch_rmse=max(scores),
                          signed_bias=float(residual.mean()), max_abs_delta=float(np.max(abs(changes))),
                          physics_rmse=fmean(batch_errors(prior - observed)))


def score(export, task, plan, *, stage, offset=0.0, delta=None):
    runs = {"training": task.train, "selection": task.selection, "test": task.reserved}[stage]
    equation = equations_for(task.family).get(plan.equation)
    if equation is None or equation.output != task.output_unit:
        raise ValueError("Choose a callable equation in this family with the requested output unit.")
    equipment = task.use == "equipment_replay"
    if equipment and plan.equation not in LAWS:
        raise ValueError("Equipment replay requires a supported equipment equation ID.")
    fixed = task.parameters if equipment else {}
    if (not plan.inputs or plan.inputs.keys() & fixed.keys()
            or plan.inputs.keys() | fixed.keys() != equation.inputs.keys()):
        raise ValueError(f"Bind these remaining inputs exactly once: {sorted(equation.inputs.keys() - fixed.keys())}")
    if any(param.unit != equation.inputs[key] for key, param in fixed.items()):
        raise ValueError("Parameter units must match the equation.")
    constants = {key: param.value for key, param in fixed.items()}
    units = {channel: equation.inputs[key] for key, channel in plan.inputs.items()}
    if len(units) != len(plan.inputs) or task.target in units:
        raise ValueError("Use distinct input channels and keep the measured target separate.")
    units[task.target] = task.output_unit
    verified = {"historian_batch_id", "verified_batch_window", "mixed_batch_evidence"}
    batches = {s["batch_id"]: s for s in export["segments"] if s["equipment_id"] == task.equipment_id}
    for run in runs:
        segment = batches.get(run, {})
        if segment.get("method") not in verified:
            raise ValueError("Every run needs a verified batch identity.")
        if segment.get("equipment_revision", task.equipment_revision) != task.equipment_revision:
            raise ValueError("Conflicting equipment revision.")

    sources = {s["document_id"]: s["sha256"] for s in export["sources"]}
    times = TypeAdapter(AwareDatetime)
    samples = {run: defaultdict(dict) for run in runs}
    cells = {run: set() for run in runs}
    raw_units, conversions = {}, {}
    for row in export["observations"]:
        run, tag = row["batch_id"], row["channel"]
        if row["equipment_id"] != task.equipment_id or run not in samples or tag not in units:
            continue
        stamp = times.validate_python(row["timestamp"])
        if row.get("available_at") and times.validate_python(row["available_at"]) > stamp:
            raise ValueError("A mapped measurement arrived late.")
        if raw_units.setdefault(tag, row["unit"]) != row["unit"]:
            raise ValueError(f"Mixed source units for {tag}.")
        scale = 1.0
        if row["unit"] != units[tag]:
            conversions[tag] = (row["unit"], units[tag])
            scale = _SCALES.get(conversions[tag]) if equipment else None
        if scale is None or row.get("quality", "good") != "good":
            raise ValueError(f"Require good measurements in {units[tag]} for {tag}.")
        value = row["value"]
        if tag in samples[run][stamp] or type(value) not in (int, float) or not isfinite(value):
            raise ValueError("Duplicate or invalid observation.")
        samples[run][stamp][tag] = value * scale if equipment else value
        if not row["source"]:
            raise ValueError("Missing source cells.")
        for ref in row["source"]:
            cell = SourceCell(sha256=sources[ref["document_id"]], line=ref["line"], column=ref["column"])
            if cell in cells[run]:
                raise ValueError("Measurements share a source cell.")
            cells[run].add(cell)

    snapshot = digest(export)
    evidence, residuals, groups = [], [], []
    for run, readings in samples.items():
        records = [readings[t] for t in sorted(readings)]
        if not records or any(row.keys() != units.keys() for row in records):
            raise ValueError("Each run needs aligned inputs and a measured target at every timestamp.")
        errors = []
        group = []
        for row in records:
            values = {key: row[channel] for key, channel in plan.inputs.items()}
            prior = equation.evaluate(**values, **constants)
            errors.append(row[task.target] - prior)
            if isinstance(plan, DesignedEquation):
                group.append((values, row[task.target], prior))
        groups.append(group)
        residuals.append(errors)
        origin = Origin(dataset_sha256=snapshot, site_id=export["site_id"], evidence_scope=export["evidence_scope"],
                        cells=tuple(sorted(cells[run], key=lambda c: (c.sha256, c.line, c.column))))
        evidence.append(BatchEvidence(batch_id=run, timestamps=len(records),
                                      measurements_sha256=digest(records), origin=origin))
    summary = dict(evidence=evidence, start=min(min(r) for r in samples.values()),
                   end=max(max(r) for r in samples.values()))
    if equipment or isinstance(plan, DesignedEquation):
        ranges = {}
        for channel in plan.inputs.values():
            values = [row[channel] for readings in samples.values() for row in readings.values()]
            ranges[channel] = (min(values), max(values))
        summary.update(channel_ranges=ranges, conversions=conversions)
        if isinstance(plan, DesignedEquation):
            return _designed_score(task, plan, equation, constants, groups, summary, stage, delta)
        return _compare(residuals, summary, stage, task.max_offset, offset)
    return Replay(**summary, mean_batch_rmse=fmean(sqrt(fmean(e**2 for e in batch)) for batch in residuals))
