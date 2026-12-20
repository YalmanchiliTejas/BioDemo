"""Convert a source-linked simulation export into equipment calibration batches."""
from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat

from .data import COHORT_SCHEMA, Batch, Cohort, Digest, Origin, RunKind, SourceCell, digest


class _Source(BaseModel):
    document_id: str
    sha256: Digest


class _Location(BaseModel):
    document_id: str
    line: int = Field(ge=1)
    column: str


class _Observation(BaseModel):
    timestamp: str
    batch_id: str | None
    equipment_id: str | None
    channel: str
    variable: str
    value: FiniteFloat
    unit: str
    source: Annotated[list[_Location], Field(min_length=1)]


class _Segment(BaseModel):
    batch_id: str
    equipment_id: str | None
    method: str


class _Export(BaseModel):
    schema_: Literal["sievance.simulation_dataset.v1"] = Field(alias="schema")
    ready: Literal[True]
    synthetic: bool
    site_id: str | None
    evidence_scope: str | None
    sources: list[_Source]
    segments: list[_Segment]
    observations: list[_Observation]


def prepare(payload: dict, *, shelf_channel: str, fluid_channel: str, ambient_channel: str,
            equipment_id: str, run_kind: RunKind, batch_ids: list[str]) -> Cohort:
    dataset = _Export.model_validate(payload)
    snapshot = digest(payload)
    channels = (shelf_channel, fluid_channel, ambient_channel)
    if len(set(channels)) != 3:
        raise ValueError("Choose three distinct temperature channels.")
    if not batch_ids or len(batch_ids) != len(set(batch_ids)):
        raise ValueError("List each complete batch ID in the cohort exactly once.")
    selected = set(batch_ids)
    segments = {item.batch_id: item for item in dataset.segments if item.equipment_id == equipment_id}
    for batch_id in batch_ids:
        if batch_id not in segments:
            raise ValueError(f"Batch {batch_id!r} is missing for {equipment_id!r} in the source export.")
        if segments[batch_id].method not in {"historian_batch_id", "verified_batch_window", "mixed_batch_evidence"}:
            raise ValueError(f"Batch {batch_id!r} needs a historian ID or verified batch record.")
    sources = {item.document_id: item.sha256 for item in dataset.sources}
    series = defaultdict(dict)
    locations = defaultdict(set)
    for reading in dataset.observations:
        if reading.equipment_id != equipment_id or reading.batch_id not in selected or reading.channel not in channels:
            continue
        if reading.unit != "K" or reading.variable != "temperature":
            raise ValueError(f"Channel {reading.channel!r} must be exported as a temperature in K.")
        timestamp = datetime.fromisoformat(reading.timestamp)
        if timestamp.tzinfo is None:
            raise ValueError("Source timestamps must include an offset.")
        utc = timestamp.astimezone(UTC)
        history = series[(reading.batch_id, reading.channel)]
        if utc in history:
            raise ValueError(f"Duplicate timestamp for {reading.channel!r} in batch {reading.batch_id!r}.")
        history[utc] = reading.value
        for location in reading.source:
            if location.document_id not in sources:
                raise ValueError("A reading references a document missing from the export manifest.")
            locations[reading.batch_id].add(SourceCell(sha256=sources[location.document_id], line=location.line, column=location.column))

    batches = []
    for batch_id in batch_ids:
        shelf, fluid, ambient = (series[(batch_id, channel)] for channel in channels)
        timestamps = sorted(shelf.keys() | fluid.keys() | ambient.keys())
        if len(timestamps) < 4:
            raise ValueError(f"Batch {batch_id!r} needs at least four aligned time points.")
        gaps = {label: len(timestamps) - len(values) for label, values in zip(channels, (shelf, fluid, ambient), strict=True)
                if len(values) != len(timestamps)}
        if gaps:
            summary = ", ".join(f"{channel} missing {count}" for channel, count in gaps.items())
            raise ValueError(f"Batch {batch_id!r} has unaligned temperature measurements: {summary}.")
        batches.append(Batch(
            batch_id=batch_id, equipment_id=equipment_id, run_kind=run_kind,
            elapsed_seconds=tuple((stamp - timestamps[0]).total_seconds() for stamp in timestamps),
            initial_shelf_temperature_k=shelf[timestamps[0]], shelf_temperature_k=tuple(shelf[stamp] for stamp in timestamps),
            fluid_temperature_k=tuple(fluid[stamp] for stamp in timestamps),
            ambient_temperature_k=tuple(ambient[stamp] for stamp in timestamps),
            origin=Origin(dataset_sha256=snapshot, site_id=dataset.site_id, evidence_scope=dataset.evidence_scope,
                          cells=tuple(sorted(locations[batch_id], key=lambda cell: (cell.sha256, cell.line, cell.column)))),
        ))
    return Cohort(schema_version=COHORT_SCHEMA, batches=tuple(batches), synthetic=dataset.synthetic)
