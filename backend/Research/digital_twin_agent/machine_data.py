"""Read one machine's aligned offline runs without crossing split boundaries."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from statistics import median

from sievance_calibration.data import BatchEvidence, Origin, SourceCell, digest, require_disjoint

from .machine import Series


@dataclass(frozen=True)
class Cohort:
    series: list[Series]
    evidence: tuple[BatchEvidence, ...]
    start: datetime
    end: datetime


def _readings(export, task, runs):
    from .data_preprocessing.evidence import instant, number

    for row in export["observations"]:
        if row["equipment_id"] != task.equipment_id or row["batch_id"] not in runs:
            continue
        tag = row["channel"]
        channel = task.equipment.channels.get(tag)
        if channel is None:
            raise ValueError(f"Account for the recorded channel {tag} in the equipment description.")
        if (row["unit"] != channel.unit or row.get("quality") != "good"
                or row.get("clock_skew") or row.get("corrupt") or row.get("saturated")):
            raise ValueError(f"Require good readings in {channel.unit} for {tag}.")
        for key in ("equipment_revision", "run_kind"):
            if row.get(key) is not None and row[key] != getattr(task, key):
                raise ValueError(f"A reading conflicts with the declared {key}.")
        stamp = instant(row["timestamp"])
        delayed = row.get("available_at") is not None and instant(row["available_at"]) > stamp
        yield row, stamp, float(number(row["value"])) or 0.0, delayed


def profile_signals(export, task):
    """Report training coverage relative to observed ticks. Never span batch boundaries."""
    channels = task.equipment.channels
    _verify_segments(export, task, task.train)
    ticks = set()
    by_channel = {tag: defaultdict(dict) for tag in channels}
    late = defaultdict(int)
    for row, stamp, value, delayed in _readings(export, task, set(task.train)):
        run, tag = row["batch_id"], row["channel"]
        ticks.add((run, stamp))
        readings = by_channel[tag][run]
        if stamp in readings:
            raise ValueError(f"Duplicate training timestamp for {tag}.")
        readings[stamp] = value
        late[tag] += delayed

    profiles = {}
    for tag, batches in by_channel.items():
        values = [v for batch in batches.values() for v in batch.values()]
        gaps = [(b-a).total_seconds() for batch in batches.values() for a, b in pairwise(sorted(batch))]
        profiles[tag] = dict(
            unit=channels[tag].unit, min=min(values, default=None), max=max(values, default=None),
            samples=len(values), missing=len(ticks)-len(values), delayed=late[tag],
            missing_runs=len(task.train)-len(batches), distinct_values=len(set(values)),
            varying_runs=sum(len(set(batch.values())) > 1 for batch in batches.values()),
            median_interval_seconds=median(gaps) if gaps else None, max_gap_seconds=max(gaps, default=None),
        )
        if tag == task.equipment.mode_channel:
            counts = Counter(values)
            modes = {name: counts[code] for name, code in task.equipment.mode_codes.items()}
            profiles[tag].update(mode_samples=modes, unmapped_samples=len(values)-sum(modes.values()))
    return profiles


def _verify_segments(export, task, runs):
    verified = {"historian_batch_id", "verified_batch_window", "mixed_batch_evidence"}
    expected = set(runs)
    found = set()
    for segment in export["segments"]:
        batch = segment["batch_id"]
        if segment["equipment_id"] != task.equipment_id or batch not in expected:
            continue
        if segment.get("method") not in verified or batch in found:
            raise ValueError("Require a unique, verified batch identity.")
        for key in ("equipment_revision", "run_kind"):
            if segment.get(key) != getattr(task, key):
                raise ValueError(f"Batch segment conflicts with the declared {key}.")
        found.add(batch)
    if not runs or expected != found or len(found) != len(runs):
        raise ValueError("Require one verified segment for each batch.")


def _modes(equipment, values, count):
    if equipment.mode_channel is None:
        return (equipment.modes[0],) * count
    lookup = {code: mode for mode, code in equipment.mode_codes.items()}
    try:
        return tuple(lookup[code] for code in values[equipment.mode_channel])
    except KeyError:
        raise ValueError("A recorded operating mode has no declared mapping.") from None


def collect(export, task, runs) -> Cohort:
    """Keep complete whole runs, in chronological order, with their source cells."""
    equipment = task.equipment
    _verify_segments(export, task, runs)
    sources = {doc["document_id"]: doc["sha256"] for doc in export["sources"]}
    if len(sources) != len(export["sources"]):
        raise ValueError("Duplicate source document identifiers.")
    grids = {run: defaultdict(dict) for run in runs}
    cells = {run: set() for run in runs}
    for row, stamp, value, delayed in _readings(export, task, grids):
        run, tag = row["batch_id"], row["channel"]
        bounds = equipment.channels[tag].bounds
        if bounds and not bounds[0] <= value <= bounds[1]:
            raise ValueError(f"Reading outside declared bounds for {tag}.")
        if delayed or tag in grids[run][stamp]:
            raise ValueError(f"Delayed or duplicate reading for {tag}.")
        grids[run][stamp][tag] = value
        if not row.get("source"):
            raise ValueError("Missing source cells.")
        for ref in row["source"]:
            if ref["document_id"] not in sources:
                raise ValueError("Unknown source document.")
            cell = SourceCell(sha256=sources[ref["document_id"]], line=ref["line"], column=ref["column"])
            if cell in cells[run]:
                raise ValueError("Measurements share a source cell.")
            cells[run].add(cell)

    snapshot = digest(export)
    series, evidence = [], []
    start = end = None
    for run, grid in grids.items():
        stamps = sorted(grid)
        if len(stamps) < 4 or any(point.keys() != equipment.channels.keys() for point in grid.values()):
            raise ValueError("Require at least four aligned observations of every channel per run.")
        if end is not None and stamps[0] <= end:
            raise ValueError("Require disjoint, chronological batch windows.")
        start, end = start or stamps[0], stamps[-1]
        times = tuple((stamp-stamps[0]).total_seconds() for stamp in stamps)
        if equipment.max_gap_seconds and any(b-a > equipment.max_gap_seconds for a, b in pairwise(times)):
            raise ValueError("Sampling gap exceeds the declared maximum.")
        values = {tag: tuple(grid[t][tag] for t in stamps) for tag in equipment.channels}
        series.append(Series(batch_id=run, times=times, values=values, modes=_modes(equipment, values, len(times))))
        origin = Origin(dataset_sha256=snapshot, site_id=export.get("site_id"),
                        evidence_scope=export.get("evidence_scope"),
                        cells=tuple(sorted(cells[run], key=lambda c: (c.sha256, c.line, c.column))))
        evidence.append(BatchEvidence(batch_id=run, timestamps=len(times), origin=origin,
                                      measurements_sha256=digest([grid[t] for t in stamps])))
    require_disjoint(("machine", tuple(evidence)))
    return Cohort(series, tuple(evidence), start, end)
