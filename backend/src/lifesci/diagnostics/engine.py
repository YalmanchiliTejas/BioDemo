"""Deterministic orchestration from typed intake to evidence and a verified draft."""
from ..ids import content_hash
from . import causal, hardware_gate
from .contracts import EvidencePacketV1, RecommendedTest, SourceCitation
from .ingestion import BatchIntake, canonical_unit, normalize, validate_intake
from .narrator import render_draft


def analyze(intake: BatchIntake, policy, mapping, precedents) -> EvidencePacketV1:
    if intake.expected_model_hash != causal.MODEL_HASH or content_hash(causal.MODEL) != causal.MODEL_HASH:
        raise ValueError("the request does not match the frozen diagnostic artifact")
    validate_intake(intake, mapping, synthetic=policy.synthetic, unit_operations=policy.unit_operations)
    assay = intake.assay
    rows = [assay, intake.genealogy, *intake.controls, *intake.materials, *intake.telemetry]
    for historical in intake.history:
        rows.extend([historical.assay, historical.genealogy])
        if historical.coa:
            rows.append(historical.coa)
    citations = []
    for index, row in enumerate(sorted(rows, key=lambda item: item.source_uri), 1):
        exact = row.model_dump(mode="json")
        citations.append(SourceCitation(citation_id=f"S{index}", source_uri=row.source_uri, record_hash=content_hash(exact),
                                        timestamp=row.timestamp, exact_value=exact))
    references = {citation.source_uri: citation.citation_id for citation in citations}
    gate, residuals = hardware_gate.inspect_hardware(intake, mapping, references, causal.MODEL["hardware_limits"])
    assay_unit = canonical_unit(assay.unit)
    value, low, high = (normalize(n, assay.unit, assay_unit) for n in (assay.value, assay.spec_low, assay.spec_high))
    if low >= high:
        raise ValueError("assay limits are indistinguishable at the approved unit precision")
    out_of_spec = not low <= value <= high
    posterior = None
    if gate.state in {"HARDWARE_FAULT_DETECTED", "INSUFFICIENT_TELEMETRY"}:
        state = "HARDWARE_FAULT_DETECTED" if gate.state == "HARDWARE_FAULT_DETECTED" else "ABSTAIN_EVIDENCE_AMBIGUOUS"
        tests = [RecommendedTest(test_id="instrument_check", title="Verify the instrument and source readings",
                                 rationale="Review calibration records and compare independent readings before attributing the assay result.",
                                 owner="Metrology", expected_information_bits=None, citation_ids=gate.citation_ids)]
    else:
        posterior, tests, abstain = causal.infer(intake, references, gate.citation_ids, out_of_spec)
        state = "ABSTAIN_EVIDENCE_AMBIGUOUS" if abstain else "QA_REVIEW_REQUIRED" if out_of_spec else "NO_OOS_OBSERVED"
    policy_hash = content_hash(policy.model_dump(mode="json"))
    mapping_hash = content_hash(mapping.model_dump(mode="json"))
    hashes = {"diagnostic_scm": causal.MODEL_HASH}
    packet = EvidencePacketV1(
        packet_id=content_hash([intake.model_dump(mode="json"), policy_hash, mapping_hash, hashes,
                                [p.model_dump(mode="json") for p in precedents]]),
        scope=policy.scope, qualification_status="SYNTHETIC_EVALUATION" if policy.synthetic else "SITE_QUALIFICATION_REQUIRED",
        cou_policy_version=policy.policy_version, policy_hash=policy_hash, mapping_version=mapping.mapping_version,
        mapping_hash=mapping_hash, model_artifact_hashes=hashes,
        batch_label=assay.batch_id, assay_out_of_spec=out_of_spec, hardware_gate_result=gate,
        physics_bypassed=gate.state == "STATIC_ASSAY_ONLY", physical_residuals=residuals, causal_posteriors=posterior,
        h_u_score=posterior.unmodeled if posterior else None, decision_state=state,
        eig_recommended_tests=tests, sme_precedents=precedents, source_citations=citations,
    )
    return packet.model_copy(update={"draft": render_draft(packet)})


def attach_precedents(packet: EvidencePacketV1, precedents) -> EvidencePacketV1:
    return packet.model_copy(update={"packet_id": content_hash([packet.packet_id, [
        p.model_dump(mode="json") for p in precedents
    ]]), "sme_precedents": precedents})
