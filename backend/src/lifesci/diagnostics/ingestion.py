"""Typed intake for release assays and inert equipment measurements."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator, model_validator

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
Number = Annotated[float, Field(ge=-1e9, le=1e9)]
Percent = Annotated[float, Field(ge=0, le=100)]
Timestamp = Annotated[AwareDatetime, BeforeValidator(lambda value: datetime.fromisoformat(value) if isinstance(value, str) else value)]
Channel = Literal["load_mass", "inlet_total", "outlet_total", "primary_pressure", "reference_pressure"]

CHANNEL_UNITS = {
    "load_mass": "kg", "inlet_total": "kg", "outlet_total": "kg",
    "primary_pressure": "kPa", "reference_pressure": "kPa",
}
# Each value is in the canonical unit for that dimension.
UNITS = {
    "kg": ("mass", 1), "g": ("mass", 0.001), "mg": ("mass", 0.000001),
    "kPa": ("pressure", 1), "Pa": ("pressure", 0.001), "bar": ("pressure", 100),
    "%": ("fraction", 1), "fraction": ("fraction", 100),
    "mg/mL": ("concentration", 1), "g/L": ("concentration", 1), "mg/L": ("concentration", 0.001),
}
CANONICAL = {"mass": "kg", "pressure": "kPa", "fraction": "%", "concentration": "mg/mL"}


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Scope(Contract):
    tenant_id: Key
    site_id: Key
    product_scope: Key


class SourceRecord(Contract):
    source_uri: Annotated[str, StringConstraints(max_length=400)]

    @field_validator("source_uri")
    @classmethod
    def validate_link(cls, value: str) -> str:
        uri = urlsplit(value)
        if (uri.scheme not in {"https", "synthetic"} or not uri.hostname or uri.username
                or uri.password or uri.query or any(c.isspace() for c in value)):
            raise ValueError("use a source record URI without credentials or query parameters")
        return value


class BatchTelemetryRecord(SourceRecord):
    batch_id: Key
    unit_op_id: Key
    equipment_id: Key
    timestamp: Timestamp
    tag_id: Key
    value: Number
    unit: Key
    calibration_status: Literal["calibrated", "out_of_calibration", "unknown"]


Unit = Annotated[str, StringConstraints(min_length=1, max_length=16)]


class LimsAssayRecord(SourceRecord):
    batch_id: Key
    sample_id: Key
    assay_type: Key
    value: Number
    unit: Unit
    spec_low: Number
    spec_high: Number
    instrument_id: Key
    analyst_id: Key
    reagent_lot: Key
    calibration_status: Literal["calibrated", "out_of_calibration", "unknown"]
    timestamp: Timestamp
    reference_value: Number | None = None

    @model_validator(mode="after")
    def valid_spec(self):
        if self.spec_low >= self.spec_high:
            raise ValueError("assay lower specification must be below its upper specification")
        return self


class RawMaterialCoARecord(SourceRecord):
    material_lot_id: Key
    supplier_id: Key
    purity_pct: Percent
    moisture_pct: Percent
    potency: Percent
    impurity_profile: dict[Key, Percent] = Field(default_factory=dict, max_length=25)
    timestamp: Timestamp


class GenealogyLink(SourceRecord):
    batch_id: Key
    parent_lot_ids: list[Key] = Field(max_length=30)
    equipment_ids: list[Key] = Field(min_length=1, max_length=12)
    site_id: Key
    tenant_id: Key
    timestamp: Timestamp

    @model_validator(mode="after")
    def unique_links(self):
        if len(set(self.parent_lot_ids)) != len(self.parent_lot_ids) or len(set(self.equipment_ids)) != len(self.equipment_ids):
            raise ValueError("genealogy links must be distinct")
        return self


class HistoricalBatch(Contract):
    assay: LimsAssayRecord
    coa: RawMaterialCoARecord | None = None
    genealogy: GenealogyLink


class BatchIntake(Contract):
    scope: Scope
    unit_op_id: Key
    equipment_id: Key
    mapping_version: Key
    assay: LimsAssayRecord
    genealogy: GenealogyLink
    controls: list[LimsAssayRecord] = Field(default_factory=list, max_length=25)
    materials: list[RawMaterialCoARecord] = Field(default_factory=list, max_length=30)
    telemetry: list[BatchTelemetryRecord] = Field(default_factory=list, max_length=600)
    history: list[HistoricalBatch] = Field(default_factory=list, max_length=30)
    expected_model_hash: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class TagMapping(Contract):
    channel: Channel
    input_unit: Unit

    @model_validator(mode="after")
    def valid_unit(self):
        normalize(0, self.input_unit, CHANNEL_UNITS[self.channel])
        return self


class MappingDefinition(Contract):
    mapping_version: Key
    telemetry_tags: dict[Key, TagMapping] = Field(max_length=5)
    # The upstream parser maps these source columns to the already-typed assay row.
    lims_columns: dict[Key, Key] = Field(max_length=8)
    lims_units: dict[Key, Unit] = Field(min_length=1, max_length=25)

    @model_validator(mode="after")
    def valid_columns(self):
        if set(self.lims_columns.values()) != {"sample_id", "assay_type", "value", "unit", "spec_low", "spec_high"} or len(self.lims_columns) != 6:
            raise ValueError("map one distinct source column to each of the six assay fields")
        channels = [tag.channel for tag in self.telemetry_tags.values()]
        if len(set(channels)) != len(channels):
            raise ValueError("a measurement channel may be mapped only once")
        for unit in self.lims_units.values():
            canonical_unit(unit)
        return self


class SiteMappingConfig(MappingDefinition):
    approved_by: Key
    approved_at: Timestamp


def canonical_unit(source: str) -> str:
    if source not in UNITS:
        raise ValueError(f"unsupported unit {source}")
    return CANONICAL[UNITS[source][0]]


def normalize(value: float, source: str, target: str) -> float:
    if canonical_unit(source) != target:
        raise ValueError(f"incompatible units {source} and {target}")
    return round(value * UNITS[source][1], 9)


def parse_lims_columns(mapping: SiteMappingConfig, columns: dict, metadata: dict) -> LimsAssayRecord:
    """Translate an exact set of mapped columns plus transport metadata to the assay contract."""
    if set(columns) != set(mapping.lims_columns):
        raise ValueError("assay has unmapped or missing LIMS columns")
    typed = {canonical: columns[raw] for raw, canonical in mapping.lims_columns.items()}
    if typed.keys() & metadata.keys():
        raise ValueError("LIMS metadata overlaps mapped columns")
    return LimsAssayRecord.model_validate_json(json.dumps({**metadata, **typed}, allow_nan=False))


def validate_intake(intake: BatchIntake, mapping: SiteMappingConfig,
                    *, synthetic: bool, unit_operations: tuple[str, ...]) -> None:
    if intake.unit_op_id not in unit_operations:
        raise ValueError("unit operation is outside the context of use")
    if intake.mapping_version != mapping.mapping_version:
        raise ValueError("mapping must be approved for this site and version")
    target = intake.assay
    current = intake.genealogy
    history = intake.history
    if len({h.assay.batch_id for h in history}) != len(history) or any(h.assay.batch_id == target.batch_id for h in history):
        raise ValueError("history must contain distinct batches independent of the target")
    if target.reference_value is not None or any(h.assay.reference_value is not None for h in history):
        raise ValueError("release assays must be separate from reference controls")
    if any(c.reference_value is None or c.batch_id != target.batch_id or c.timestamp > target.timestamp
           for c in intake.controls):
        raise ValueError("reference controls require known values and must precede the target assay")
    if any(a.assay.timestamp >= target.timestamp for a in history):
        raise ValueError("historical assays must precede the target assay")
    if any(g.tenant_id != intake.scope.tenant_id or g.site_id != intake.scope.site_id
           or g.batch_id != a.batch_id or g.timestamp > a.timestamp or intake.equipment_id not in g.equipment_ids
           for a, g in [(target, current), *((h.assay, h.genealogy) for h in history)]):
        raise PermissionError("genealogy evidence is outside the batch, tenant, site, or equipment scope")
    if len({m.material_lot_id for m in intake.materials}) != len(intake.materials):
        raise ValueError("material certificates must be distinct")
    if any(m.material_lot_id not in current.parent_lot_ids or m.timestamp > target.timestamp for m in intake.materials):
        raise ValueError("material certificate must predate the assay and belong to batch genealogy")
    if any(h.coa and (h.coa.material_lot_id not in h.genealogy.parent_lot_ids or h.coa.timestamp > h.assay.timestamp)
           for h in history):
        raise ValueError("historical certificates must predate the assay and belong to its genealogy")
    assays = [target, *intake.controls, *(h.assay for h in history)]
    for assay in assays:
        if (assay.assay_type != target.assay_type or mapping.lims_units.get(assay.assay_type) != assay.unit):
            raise ValueError("assay method or unit is missing from the approved mapping")
    telemetry_keys = set()
    for row in intake.telemetry:
        if ((row.batch_id, row.unit_op_id, row.equipment_id) != (target.batch_id, intake.unit_op_id, intake.equipment_id)
                or row.timestamp > target.timestamp):
            raise ValueError("telemetry must belong to the target equipment, operation, and batch and precede the assay")
        tag = mapping.telemetry_tags.get(row.tag_id)
        if tag is None or tag.input_unit != row.unit:
            raise ValueError(f"telemetry tag or unit is missing from the approved mapping: {row.tag_id}")
        key = (tag.channel, row.timestamp)
        if key in telemetry_keys:
            raise ValueError(f"duplicate observation for tag {row.tag_id} and timestamp")
        telemetry_keys.add(key)
    rows = [current, *assays, *intake.materials, *intake.telemetry, *(h.genealogy for h in history),
            *(h.coa for h in history if h.coa)]
    if len({r.source_uri for r in rows}) != len(rows):
        raise ValueError("each source record must have a distinct URI")
    if any(r.source_uri.startswith("synthetic:") != synthetic for r in rows):
        raise ValueError("source records must match the declared synthetic or site context")
