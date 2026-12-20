"""Validated batch, replay, and lineage contracts."""
from __future__ import annotations

from hashlib import sha256
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints, model_validator

COHORT_SCHEMA = "sievance.shelf_thermal_batches.v1"
RunKind = Literal["empty_chamber", "inert_load"]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Temperature = Annotated[FiniteFloat, Field(gt=0, le=2000)]
Timeline = Annotated[tuple[FiniteFloat, ...], Field(min_length=4, max_length=20_000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def digest(value: object) -> str:
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class SourceCell(Contract):
    sha256: Digest
    line: int = Field(ge=1)
    column: Identifier


class Origin(Contract):
    dataset_sha256: Digest
    site_id: str | None = None
    evidence_scope: str | None = None
    cells: tuple[SourceCell, ...] = Field(min_length=1)


class ReplayInput(Contract):
    batch_id: Identifier
    equipment_id: Identifier
    run_kind: RunKind
    elapsed_seconds: Timeline
    fluid_temperature_k: tuple[Temperature, ...]
    ambient_temperature_k: tuple[Temperature, ...]
    initial_shelf_temperature_k: Temperature

    @model_validator(mode="after")
    def aligned(self) -> "ReplayInput":
        t = self.elapsed_seconds
        if t[0] != 0 or any(right <= left for left, right in zip(t, t[1:])):
            raise ValueError("Elapsed seconds must start at zero and increase strictly.")
        if len(t) != len(self.fluid_temperature_k) or len(t) != len(self.ambient_temperature_k):
            raise ValueError("Fluid and ambient temperatures must share the elapsed-time grid.")
        return self


class Batch(ReplayInput):
    shelf_temperature_k: tuple[Temperature, ...]
    origin: Origin | None = None

    @model_validator(mode="after")
    def aligned_measurements(self) -> "Batch":
        if len(self.shelf_temperature_k) != len(self.elapsed_seconds):
            raise ValueError("Observed shelf temperatures must share the elapsed-time grid.")
        if self.shelf_temperature_k[0] != self.initial_shelf_temperature_k:
            raise ValueError("The initial shelf temperature must match the first observation.")
        return self

    def replay_input(self) -> ReplayInput:
        return ReplayInput.model_validate(self.model_dump(exclude={"shelf_temperature_k", "origin"}))


class BatchEvidence(Contract):
    batch_id: Identifier
    measurements_sha256: Digest
    timestamps: int = Field(ge=4)
    origin: Origin | None

    @classmethod
    def from_batch(cls, batch: Batch) -> "BatchEvidence":
        return cls(batch_id=batch.batch_id, timestamps=len(batch.elapsed_seconds), origin=batch.origin,
                   measurements_sha256=digest(batch.model_dump(mode="json", exclude={"batch_id", "origin"})))


class Cohort(Contract):
    schema_version: Literal["sievance.shelf_thermal_batches.v1"]
    batches: tuple[Batch, ...] = Field(min_length=1)
    synthetic: bool

    @model_validator(mode="after")
    def single_configuration(self) -> "Cohort":
        if len({(batch.equipment_id, batch.run_kind) for batch in self.batches}) != 1:
            raise ValueError("A cohort must use one equipment ID and run kind.")
        require_disjoint(("cohort", self.evidence))
        return self

    @property
    def configuration(self) -> tuple[str, RunKind]:
        return self.batches[0].equipment_id, self.batches[0].run_kind

    @property
    def evidence(self) -> tuple[BatchEvidence, ...]:
        return tuple(BatchEvidence.from_batch(batch) for batch in self.batches)


def require_disjoint(*groups: tuple[str, tuple[BatchEvidence, ...]]) -> None:
    ids: dict[str, str] = {}
    hashes: dict[str, str] = {}
    cells: dict[SourceCell, str] = {}
    scopes = set()
    for role, group in groups:
        for batch in group:
            label = f"{role} batch {batch.batch_id!r}"
            if batch.batch_id in ids:
                raise ValueError(f"Repeated batch ID in {ids[batch.batch_id]} and {label}.")
            if batch.measurements_sha256 in hashes:
                raise ValueError(f"Identical measurements in {hashes[batch.measurements_sha256]} and {label}.")
            ids[batch.batch_id] = hashes[batch.measurements_sha256] = label
            if batch.origin:
                scopes.add((batch.origin.site_id, batch.origin.evidence_scope))
                for cell in set(batch.origin.cells):
                    if cell in cells:
                        raise ValueError(f"Overlapping source cells in {cells[cell]} and {label}.")
                    cells[cell] = label
    if len(scopes) > 1:
        raise ValueError("Source-linked cohorts must share one site and evidence scope.")
