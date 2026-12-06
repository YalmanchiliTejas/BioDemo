"""Evidence packet and context-of-use contracts shared by REST and MCP."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, FiniteFloat, StringConstraints

from .ingestion import Contract, Key, Note, Number, Scope, SourceRecord, Timestamp

Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Probability = Annotated[float, Field(ge=0, le=1)]
Outcome = Literal["CONFIRMED_LAB_ERROR", "CONFIRMED_PROCESS_DRIFT", "CONFIRMED_SENSOR_FAULT", "UNRESOLVED"]
Decision = Literal["HARDWARE_FAULT_DETECTED", "ABSTAIN_EVIDENCE_AMBIGUOUS", "QA_REVIEW_REQUIRED", "NO_OOS_OBSERVED"]


class ContextOfUse(Contract):
    scope: Scope
    site_label: Note
    product_label: Note
    unit_operations: tuple[Key, ...] = Field(min_length=1, max_length=12)
    policy_version: Key
    allowed_modes: tuple[Literal["GMP_TRIAGE", "MSAT_SANDBOX"], ...] = ("GMP_TRIAGE", "MSAT_SANDBOX")
    synthetic: bool = False
    # A deployment enrolls a scope for read-only, non-biological equipment and release assay review.
    intended_use: Literal["INERT_EQUIPMENT_AND_RELEASE_ASSAY"] = "INERT_EQUIPMENT_AND_RELEASE_ASSAY"


class SourceCitation(Contract):
    citation_id: Key
    source_uri: str
    record_hash: Hash
    timestamp: Timestamp
    exact_value: dict


class HardwareGateResult(Contract):
    state: Literal["PASSED", "STATIC_ASSAY_ONLY", "HARDWARE_FAULT_DETECTED", "INSUFFICIENT_TELEMETRY"]
    issues: list[str]
    citation_ids: list[Key]


class PhysicalResidual(Contract):
    timestamp: Timestamp
    measurement: Literal["mass_balance", "pressure_agreement"]
    observed: Number
    reference: Number
    residual: FiniteFloat
    unit: Literal["kg", "kPa"]
    citation_ids: list[Key]


class CausalPosteriors(Contract):
    phase_i_lab: Probability
    phase_ii_process_material: Probability
    unmodeled: Probability
    entropy_bits: float
    citation_ids: list[Key]


class RecommendedTest(Contract):
    test_id: Key
    title: str
    rationale: str
    owner: Literal["QA", "Metrology"]
    expected_information_bits: float | None
    requires_qa_authorization: Literal[True] = True
    citation_ids: list[Key]


class SMEPrecedentRecord(Contract):
    revision: Literal[1] = 1
    status: Literal["NON_BINDING"] = "NON_BINDING"
    outcome: Outcome
    observed_at: Timestamp
    evidence_uri: str


class DraftLine(Contract):
    claim_id: Key
    text: str
    citation_ids: list[Key]


class EvidencePacketV1(Contract):
    schema_version: Literal["EvidencePacketV1"] = "EvidencePacketV1"
    packet_id: Hash
    scope: Scope
    execution_mode: Literal["GMP_TRIAGE"] = "GMP_TRIAGE"
    qualification_status: Literal["SYNTHETIC_EVALUATION", "SITE_QUALIFICATION_REQUIRED"]
    cou_policy_version: Key
    policy_hash: Hash
    mapping_version: Key
    mapping_hash: Hash
    model_artifact_hashes: dict[str, Hash]
    batch_label: Key
    assay_out_of_spec: bool
    hardware_gate_result: HardwareGateResult
    physics_bypassed: bool
    physical_residuals: list[PhysicalResidual]
    causal_posteriors: CausalPosteriors | None
    h_u_score: Probability | None
    decision_state: Decision
    eig_recommended_tests: list[RecommendedTest]
    sme_precedents: list[SMEPrecedentRecord]
    source_citations: list[SourceCitation]
    draft: list[DraftLine] = Field(default_factory=list)


class PacketQuery(Contract):
    scope: Scope
    packet_id: Hash


class OutcomeInput(PacketQuery, SourceRecord):
    test_id: Key
    outcome: Outcome
    note: Note | None = None
    observed_at: Timestamp


class ReviewInput(PacketQuery):
    decision: Literal["REVIEWED", "MORE_EVIDENCE_REQUESTED"]
    reason: Note


class ApproveOutcome(PacketQuery):
    outcome_id: Hash
    reason: Note


class ApproveMapping(Contract):
    scope: Scope
    mapping_version: Key


class SandboxInput(Contract):
    scope: Scope
    observed_change_kg: Number
    inlet_change_kg: Annotated[float, Field(ge=0, le=1000)]
    outlet_change_kg: Annotated[float, Field(ge=0, le=1000)]
    tolerance_kg: Annotated[float, Field(gt=0, le=50)]
