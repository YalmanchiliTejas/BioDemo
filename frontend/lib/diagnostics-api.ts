import { authHeaders, authMode, redirectToSignIn, SIGNED_OUT_MESSAGE } from './auth';
import { PROCESS_API } from './process-api';

export type Scope = { tenant_id: string; site_id: string; product_scope: string };
export type ScopeOption = {
  scope: Scope; site_label: string; product_label: string; synthetic: boolean; policy_version: string;
  unit_operations: string[]; allowed_modes: ('GMP_TRIAGE' | 'MSAT_SANDBOX')[];
  capabilities: { run: boolean; log_outcome: boolean; export: boolean; propose_mapping: boolean; qa_review: boolean };
};
export type Catalog = {
  scopes: ScopeOption[]; model_artifact_hash: string; scenarios: { key: string; label: string }[];
};
type Citation = {
  citation_id: string; source_uri: string; record_hash: string; timestamp: string; exact_value: Record<string, unknown>;
};
export type Residual = {
  timestamp: string; measurement: 'mass_balance' | 'pressure_agreement';
  observed: number; reference: number; residual: number; unit: 'kg' | 'kPa'; citation_ids: string[];
};
export type Decision = 'HARDWARE_FAULT_DETECTED' | 'ABSTAIN_EVIDENCE_AMBIGUOUS' | 'QA_REVIEW_REQUIRED' | 'NO_OOS_OBSERVED';
export type OutcomeValue = 'CONFIRMED_LAB_ERROR' | 'CONFIRMED_PROCESS_DRIFT' | 'CONFIRMED_SENSOR_FAULT' | 'UNRESOLVED';
export type EvidencePacket = {
  packet_id: string; batch_label: string; assay_out_of_spec: boolean; physics_bypassed: boolean;
  qualification_status: 'SYNTHETIC_EVALUATION' | 'SITE_QUALIFICATION_REQUIRED';
  cou_policy_version: string; mapping_version: string; decision_state: Decision;
  hardware_gate_result: { state: 'PASSED' | 'STATIC_ASSAY_ONLY' | 'HARDWARE_FAULT_DETECTED' | 'INSUFFICIENT_TELEMETRY';
    issues: string[]; citation_ids: string[] };
  physical_residuals: Residual[];
  causal_posteriors: { phase_i_lab: number; phase_ii_process_material: number; unmodeled: number; entropy_bits: number } | null;
  eig_recommended_tests: {
    test_id: string; title: string; rationale: string; owner: string; expected_information_bits: number | null; citation_ids: string[];
  }[];
  sme_precedents: { outcome: OutcomeValue; evidence_uri: string; observed_at: string }[];
  source_citations: Citation[];
  draft: { claim_id: string; text: string; citation_ids: string[] }[];
};
export type PacketSummary = Pick<EvidencePacket, 'packet_id' | 'batch_label' | 'decision_state'> & { recorded_at: string };
export type CheckOutcome = {
  outcome_id: string; test_id: string; outcome: OutcomeValue; source_uri: string; note: string | null;
  observed_at: string; status: 'PENDING_QA' | 'QA_VERIFIED';
};
export type ReviewState = {
  reviews: { decision: 'REVIEWED' | 'MORE_EVIDENCE_REQUESTED'; reason: string; signed_at: string }[];
  outcomes: CheckOutcome[];
};
export type Mapping = {
  mapping_version: string;
  telemetry_tags: Record<string, { channel: string; input_unit: string }>;
  lims_columns: Record<string, string>;
  lims_units: Record<string, string>;
};
export type MappingEntry = { status: 'PENDING_QA' | 'APPROVED' | 'APPROVED_FIXTURE'; mapping: Mapping };
export type SandboxResult = {
  observed_kg: number; reference_kg: number; residual_kg: number; tolerance_kg: number; within_tolerance: boolean;
};
export type AuditPackage = {
  audit_chain: { integrity: 'VERIFIED' | 'FAILED'; entries: {
    sequence: number; timestamp_utc: string; action: string; entry_sha256: string;
  }[] };
};

export const scopeQuery = (scope: Scope) => new URLSearchParams(scope).toString();
export const outcomeLabels: Record<OutcomeValue, string> = {
  CONFIRMED_LAB_ERROR: 'Confirmed laboratory error',
  CONFIRMED_PROCESS_DRIFT: 'Confirmed process drift',
  CONFIRMED_SENSOR_FAULT: 'Confirmed sensor fault',
  UNRESOLVED: 'Unresolved',
};
export const decisionLabels: Record<Decision, string> = {
  HARDWARE_FAULT_DETECTED: 'Instrument fault detected',
  ABSTAIN_EVIDENCE_AMBIGUOUS: 'Attribution unresolved',
  QA_REVIEW_REQUIRED: 'Ready for QA review',
  NO_OOS_OBSERVED: 'Result within specification',
};

async function request(path: string, body?: unknown) {
  const response = await fetch(`${PROCESS_API}/v1/diagnostics${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'Content-Type': 'application/json', ...(await authHeaders()) },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  });
  if (response.status === 401 && authMode() === 'supabase') {
    redirectToSignIn();
    throw new Error(SIGNED_OUT_MESSAGE);
  }
  if (!response.ok) {
    if (response.status === 403) throw new Error('You do not have access to this diagnostic action or scope.');
    const data = await response.json().catch(() => ({}));
    const validation = Array.isArray(data.detail) ? data.detail[0] : undefined;
    const reason = validation ? `${validation.loc?.slice(1).join(' › ')} · ${validation.msg}` : data.detail;
    throw new Error(typeof reason === 'string' ? reason : 'Could not reach the diagnostic service.');
  }
  return response;
}

export async function diagnosticRequest<T>(path: string, body?: unknown): Promise<T> {
  return (await request(path, body)).json();
}

export async function downloadAudit(query: string, format: 'json' | 'pdf') {
  const response = await request(`/audit${format === 'pdf' ? '.pdf' : ''}?${query}`);
  const url = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = `sievance-diagnostic-audit.${format}`;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 2000);
}
