"""Join an authorized snapshot without changing the source records."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import groupby
from math import isfinite
from statistics import median
from typing import Annotated

from pydantic import Field, FiniteFloat, field_validator, model_validator
from sievance_calibration.data import Contract, Identifier, RunKind, SourceCell, digest

from ..harness import Parameter


class Channel(Contract):
    unit: Identifier
    flatline_samples: int | None = Field(default=None, ge=2)
    limits: tuple[FiniteFloat, FiniteFloat] | None = None
    revision_jump: Annotated[FiniteFloat, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.limits and self.limits[0] >= self.limits[1]:
            raise ValueError("Provide increasing sensor limits.")
        return self


class Screen(Contract):
    family: Identifier
    equation: Identifier
    target: Identifier
    inputs: dict[Identifier, Identifier]
    tolerance: Annotated[FiniteFloat, Field(gt=0)]
    # Fixed, source-linked ratings are validated against the catalog at screening.
    parameters: dict[Identifier, Parameter] = Field(default_factory=dict)


class Spec(Contract):
    equipment_revision: Identifier
    run_kind: RunKind | None = None
    channels: dict[Identifier, Channel] = Field(min_length=1)
    max_gap_seconds: Annotated[FiniteFloat, Field(gt=0)] | None = None
    screen: Screen | None = None
    development_fault_ids: tuple[str, ...] = ()

    @field_validator("development_fault_ids")
    @classmethod
    def distinct_faults(cls, ids):
        if len(set(ids)) != len(ids) or any(not key or key.strip() != key for key in ids):
            raise ValueError("Use distinct, nonempty development fault IDs without surrounding whitespace.")
        return tuple(sorted(ids))


def instant(value):
    if not isinstance(value, str) or len(value) < 16 or value[10] not in "T ":
        raise ValueError("Expected an offset-aware timestamp.")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("Expected an offset-aware timestamp.")
    return stamp.astimezone(UTC)


def number(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Expected a finite number.")
    return value


# Only explicit conversions. Unknown units never receive a guessed scale.
_CONVERSIONS = {
    ("C", "K"): (1, 273.15), ("°C", "K"): (1, 273.15), ("degC", "K"): (1, 273.15),
    ("F", "K"): (5/9, 273.15 - 32*5/9), ("kPa", "Pa"): (1000, 0),
    ("bar", "Pa"): (100000, 0), ("kW", "W"): (1000, 0),
    ("L/min", "m^3/s"): (1/60000, 0), ("rpm", "1/s"): (1/60, 0),
}


@dataclass
class Run:
    batch_id: str | None
    records: dict = field(default_factory=lambda: defaultdict(list))
    rows: list = field(default_factory=list)
    grid: dict = field(default_factory=lambda: defaultdict(dict))
    invalid: set = field(default_factory=set)
    review: set = field(default_factory=set)
    archive: set = field(default_factory=set)
    fault: bool = False
    window: tuple | None = None

    @property
    def route(self):
        if self.archive:
            return "prior_revision"
        if self.invalid:
            return "trash"
        if self.review:
            return "review"
        return "fault" if self.fault else "clean"

    @property
    def start(self):
        return self.window[0] if self.window else min(self.grid)

    @property
    def end(self):
        return self.window[1] if self.window else max(self.grid)

    def evidence(self):
        return dict(batch_id=self.batch_id, records=dict(self.records), observations=self.rows,
                    reasons=sorted(self.archive | self.review | self.invalid))


def _inspect(run, spec, cutoff):
    records = run.records
    kinds = {r["run_kind"] for group in records.values() for r in group if r.get("run_kind")}
    kinds.update(row["run_kind"] for row in run.rows if row.get("run_kind"))
    if spec.run_kind and kinds and kinds != {spec.run_kind}:
        run.review.add("unmatched_run_kind")
    for record in records["mes"]:
        if record.get("aborted") or record.get("status") == "aborted":
            run.review.add("aborted")
        if record.get("mode", "auto") not in ("AUTO", "auto") or record.get("saturated"):
            run.review.add("manual_or_saturated")
    for name in ("qms", "cmms"):
        if len(records[name]) != 1:
            run.review.add(f"missing_or_conflicting_{name}")
    for record in records["qms"]:
        status = record.get("status")
        if status == "confirmed_fault" and isinstance(record.get("fault_id"), str) and record["fault_id"].strip():
            run.fault = True
        elif status != "released" or record.get("deviation") or record.get("fault_id"):
            run.review.add("unresolved_disposition")
        if record.get("aborted"):
            run.review.add("aborted")
    for record in records["cmms"]:
        if record.get("calibration") != "pass":
            run.review.add("calibration_unverified")
    revisions = {r["equipment_revision"] for group in records.values() for r in group
                 if r.get("equipment_revision")}
    revisions.update(row["equipment_revision"] for row in run.rows if row.get("equipment_revision"))
    if len(revisions) != 1:
        run.review.add("missing_or_conflicting_revision")
    elif spec.equipment_revision not in revisions:
        run.archive.add("different_revision")
    for segment in records["segments"]:
        if segment.get("method") not in {"historian_batch_id", "verified_batch_window", "mixed_batch_evidence"}:
            run.review.add("unverified_boundaries")
    if len(records["segments"]) > 1:
        run.review.add("duplicate_segment")
    for record in records["lims"]:
        try:
            pulled = instant(record["sample_time"])
            if not run.window or not run.start <= pulled < run.end:
                run.review.add("unverified_sample_time")
        except (ValueError, KeyError, OverflowError):
            run.review.add("invalid_sample_time")
    if not run.grid:
        run.review.add("missing_readings")
        return
    if cutoff:
        if run.end <= cutoff and max(run.grid) < cutoff:
            run.archive.add("before_overhaul")
        elif run.start < cutoff:
            run.review.add("overhaul_during_run")
    times = sorted(run.grid)
    if len(times) < 4 or any(spec.channels.keys() != row.keys() for row in run.grid.values()):
        run.invalid.add("incomplete_alignment")
        return
    if spec.max_gap_seconds:
        bounds = [run.start, *times, run.end]
        if any((b-a).total_seconds() > spec.max_gap_seconds for a, b in zip(bounds, bounds[1:])):
            run.invalid.add("missing_interval")
    for tag, channel in spec.channels.items():
        values = [run.grid[t][tag]["value"] for t in times]
        if channel.flatline_samples and any(len(list(g)) >= channel.flatline_samples for _, g in groupby(values)):
            run.invalid.add(f"flatline:{tag}")
        if channel.limits and (min(values) <= channel.limits[0] or max(values) >= channel.limits[1]):
            run.review.add(f"saturation:{tag}")


def _read(run, row, stamp, asset, spec, sources, owners):
    tag = row.get("channel")
    if tag not in spec.channels:
        return
    quality = row.get("quality")
    if quality in ("bad", "dead", "invalid") or row.get("clock_skew") or row.get("corrupt"):
        run.invalid.add("sensor_or_clock_error")
    elif quality != "good":
        run.review.add("unverified_quality")
    if row.get("mode", "auto") not in ("auto", "AUTO") or row.get("saturated"):
        run.review.add("manual_or_saturated")
    if row.get("available_at") is not None and instant(row["available_at"]) > stamp:
        run.invalid.add("late_reading")
    if tag in run.grid[stamp]:
        run.invalid.add("duplicate_timestamp")
    if not row.get("source"):
        run.invalid.add("no_source")
    refs = []
    for ref in row.get("source", []):
        doc = ref["document_id"]
        cell = SourceCell(sha256=sources[doc], line=ref["line"], column=ref["column"])
        if cell in owners:
            owners[cell].invalid.add("reused_source")
            run.invalid.add("reused_source")
        owners[cell] = run
        refs.append(dict(document_id=doc, line=cell.line, column=cell.column))
    unit = spec.channels[tag].unit
    scale, offset = (1, 0) if row["unit"] == unit else _CONVERSIONS[row["unit"], unit]
    value = float(number(number(row["value"]) * scale + offset)) or 0.0
    normalized = dict(equipment_id=asset, batch_id=run.batch_id, channel=tag, source=refs,
                      value=value, unit=unit, timestamp=stamp.isoformat(), quality="good")
    if unit == "K":
        normalized["variable"] = "temperature"
        if not 0 < value <= 2000:
            run.invalid.add("temperature_range")
    if row["unit"] != unit:
        normalized.update(original_unit=row["unit"], original_value=row["value"])
    run.grid[stamp][tag] = normalized


def _windows(runs):
    windows = []
    for run in runs.values():
        for record in run.records["mes"]:
            try:
                start, end = instant(record["start"]), instant(record["end_exclusive"])
                if start >= end:
                    raise ValueError
                if run.window:
                    run.review.add("duplicate_window")
                run.window = start, end
                windows.append((start, end, run))
                for phase in record.get("phases", []):
                    if not start <= instant(phase["start"]) < instant(phase["end_exclusive"]) <= end:
                        run.review.add("phase_outside_window")
            except (KeyError, ValueError, TypeError, OverflowError):
                run.review.add("invalid_window")
    windows.sort(key=lambda w: w[0])
    active = None
    for start, end, run in windows:
        if active and start < active[0]:
            active[1].review.add("overlapping_windows")
            run.review.add("overlapping_windows")
        if not active or end > active[0]:
            active = end, run
    return windows


def _check_overlap(runs):
    # Check source reuse and time overlap before allocating any development data.
    previous = None
    fingerprints = {}
    for run in sorted((r for r in runs if r.grid), key=lambda r: r.start):
        if previous and (run.start < previous.end or min(run.grid) <= max(previous.grid)):
            previous.review.add("overlapping_runs")
            run.review.add("overlapping_runs")
        if not previous or run.end > previous.end:
            previous = run
        if not run.invalid:
            series = [{k: row["value"] for k, row in run.grid[t].items()} for t in sorted(run.grid)]
            other = fingerprints.setdefault(digest(series), run)
            if other is not run:
                run.review.add("duplicate_measurements")
                other.review.add("duplicate_measurements")


def _check_jumps(runs, spec):
    # Use only explicitly designated revision indicators, never fit the model here.
    eligible = sorted((r for r in runs if r.route == "clean"), key=lambda r: r.start)
    for tag, channel in spec.channels.items():
        if channel.revision_jump is None:
            continue
        levels = [median(values[tag]["value"] for values in r.grid.values()) for r in eligible]
        for i in range(len(levels) - 2, 1, -1):
            left, right = levels[i-2:i], levels[i:i+2]
            if max(min(right) - max(left), min(left) - max(right)) >= channel.revision_jump:
                for run in runs:
                    if run.grid and run.start < eligible[i].start:
                        run.archive.add(f"prior_change_point:{tag}")
                break


def join(asset, spec, snapshot):
    history = snapshot["historian"]
    rows = history["observations"]
    if history.get("schema") == "sievance.simulation_dataset.v1":
        if history.get("ready") is not True:
            raise ValueError("Expected a ready simulation export.")
    elif history.get("schema") != "sievance.historian_snapshot.v1":
        raise ValueError("Expected a historian snapshot or a simulation export.")
    if history["counts"]["observations"] != len(rows) or any(i.get("blocking") for i in history.get("issues", [])):
        raise ValueError("Resolve incomplete or blocked historian evidence.")
    if type(history.get("synthetic")) is not bool:
        raise ValueError("Declare the synthetic status.")
    sources = {s["document_id"]: s["sha256"] for s in history["sources"]}
    if len(sources) != len(history["sources"]):
        raise ValueError("Duplicate source identifiers.")
    runs = {}

    def get(key):
        if not isinstance(key, str) or not key.strip() or key != key.strip() or len(key) > 240:
            raise ValueError("Expected an unambiguous batch ID.")
        return runs.setdefault(key, Run(key))

    for name in ("segments", "mes", "qms", "cmms", "lims"):
        for record in (history if name == "segments" else snapshot).get(name, []):
            if record["equipment_id"] == asset:
                run = get(record["batch_id"])
                run.records[name].append(record)
                if name != "segments" and not record.get("source"):
                    run.review.add(f"missing_{name}_source")
    cutoff = max((instant(e["timestamp"]) for e in snapshot.get("overhauls", [])
                  if e["equipment_id"] == asset), default=None)
    windows = _windows(runs)
    starts = [w[0] for w in windows]
    owners = {}
    unassigned = Run(None, review={"unassigned_readings"})
    corrupt = Run(None, invalid={"invalid_timestamp"})
    for row in rows:
        if row["equipment_id"] != asset:
            continue
        key = row.get("batch_id")
        run = get(key) if key else None
        try:
            stamp = instant(row["timestamp"])
        except (KeyError, ValueError, OverflowError):
            run = run or corrupt
            run.invalid.add("invalid_timestamp")
            run.rows.append(row)
            continue
        i = bisect_right(starts, stamp) - 1
        matched = windows[i][2] if i >= 0 and stamp < windows[i][1] else None
        if run and matched and run is not matched:
            matched.review.add("batch_conflict")
            run.review.add("batch_conflict")
        run = run or matched or unassigned
        run.rows.append(row)
        if run.window and not run.start <= stamp < run.end:
            run.review.add("outside_batch_window")
        try:
            _read(run, row, stamp, asset, spec, sources, owners)
        except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
            run.invalid.add("invalid_measurement_or_source")
    for run in runs.values():
        _inspect(run, spec, cutoff)
    result = list(runs.values())
    _check_overlap(result)
    _check_jumps(result, spec)
    result.extend(r for r in (corrupt, unassigned) if r.rows)
    if not result:
        raise ValueError("No evidence for this equipment ID.")
    return result, sources
