"""Deterministic default narrator and closed-vocabulary verification for draft rendering."""
from .contracts import DraftLine, EvidencePacketV1

DECISIONS = {
    "HARDWARE_FAULT_DETECTED": "Instrument checks flagged a fault. Review equipment evidence before attribution.",
    "ABSTAIN_EVIDENCE_AMBIGUOUS": "The evidence leaves attribution unresolved. QA can review the ranked checks.",
    "QA_REVIEW_REQUIRED": "The model estimates competing explanations. QA review is required.",
    "NO_OOS_OBSERVED": "The supplied result is within its recorded specification.",
}


def approved_claims(packet: EvidencePacketV1) -> dict[str, DraftLine]:
    """Build the only sentences permitted in the draft directly from typed evidence."""
    assay = next(s for s in packet.source_citations
                 if s.exact_value.get("batch_id") == packet.batch_label and "spec_high" in s.exact_value
                 and s.exact_value.get("reference_value") is None)
    raw = assay.exact_value
    lines = [DraftLine(claim_id="assay", text=f"Batch {packet.batch_label} measured {raw['value']:g} {raw['unit']} "
                       f"against limits of {raw['spec_low']:g} to {raw['spec_high']:g} {raw['unit']}.",
                       citation_ids=[assay.citation_id])]
    decision_ids = packet.hardware_gate_result.citation_ids
    if packet.causal_posteriors:
        p = packet.causal_posteriors
        decision_ids = p.citation_ids
        lines.append(DraftLine(claim_id="hypotheses", text=f"Model estimates: lab {p.phase_i_lab:.1%}, "
                               f"process/material {p.phase_ii_process_material:.1%}, unmodeled {p.unmodeled:.1%}.",
                               citation_ids=p.citation_ids))
    if packet.physical_residuals:
        r = max(packet.physical_residuals, key=lambda item: abs(item.residual)
                if item.measurement == "mass_balance" else -1)
        if r.measurement == "mass_balance":
            lines.append(DraftLine(claim_id="mass_balance", text=f"Largest mass balance residual: {r.residual:g} {r.unit}.",
                                   citation_ids=r.citation_ids))
    lines.append(DraftLine(claim_id="decision", text=DECISIONS[packet.decision_state],
                           citation_ids=decision_ids or [assay.citation_id]))
    if packet.eig_recommended_tests:
        top = packet.eig_recommended_tests[0]
        lines.append(DraftLine(claim_id="next_check", text=top.title + ".", citation_ids=top.citation_ids))
    return {line.claim_id: line for line in lines}


def verify_draft(packet: EvidencePacketV1, candidate: list[DraftLine]) -> list[DraftLine]:
    # Exact typed equality checks claims, quantities, entities, and ordered citation bindings.
    allowed = approved_claims(packet)
    if not candidate or {line.claim_id for line in candidate} != allowed.keys() or len(candidate) != len(allowed):
        raise ValueError("draft must include every approved claim exactly once")
    if any(allowed[line.claim_id] != line for line in candidate):
        raise ValueError("draft differs from the approved claims or citations")
    return candidate


def render_draft(packet: EvidencePacketV1) -> list[DraftLine]:
    return verify_draft(packet, list(approved_claims(packet).values()))
