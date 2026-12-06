'use client';

import { useEffect, useRef, useState, type FormEvent } from 'react';
import { Activity, ArrowUpRight, Check, ChevronRight, ClipboardCheck, FileText, ShieldAlert, X } from 'lucide-react';
import {
  decisionLabels, diagnosticRequest, outcomeLabels, scopeQuery,
  type EvidencePacket, type Residual, type ReviewState, type ScopeOption,
} from '@/lib/diagnostics-api';
import styles from './diagnostics.module.css';

const gates = {
  PASSED: 'Equipment checks passed',
  STATIC_ASSAY_ONLY: 'Static assay only',
  HARDWARE_FAULT_DETECTED: 'Equipment check stopped attribution',
  INSUFFICIENT_TELEMETRY: 'Incomplete equipment evidence',
};
const dateLabel = (value: string) => new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC',
}).format(new Date(value));
const displayNumber = (value: number) => new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 }).format(value);
const percent = (p: number) => `${(p * 100).toFixed(1)}%`;

export const errorMessage = (error: unknown) => error instanceof Error ? error.message : 'The request could not be completed.';

function References({ ids, open }: { ids: string[]; open: (ids: string[]) => void }) {
  if (!ids.length) return null;
  return <button type="button" className={styles.reference} onClick={() => open(ids)}>
    <FileText size={13} aria-hidden /> {ids.length === 1 ? `[${ids[0]}] View source` : `View ${ids.length} sources`}
  </button>;
}

function SourceDialog({ sources, close }: { sources: EvidencePacket['source_citations']; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  return <dialog className={styles.dialog} ref={dialog} onClose={close} aria-labelledby="diagnostic-sources">
    <div className={styles.dialogHeader}>
      <h2 id="diagnostic-sources">Source records</h2>
      <button type="button" className="chrome-icon" aria-label="Close source records" onClick={() => dialog.current?.close()}><X size={18} /></button>
    </div>
    {sources.map(source => <details key={source.citation_id} open={sources.length === 1} className={styles.source}>
      <summary><strong>[{source.citation_id}]</strong> {source.source_uri}</summary>
      <div className={styles.stack}>
        <span>{dateLabel(source.timestamp)} UTC</span>
        <dl className={styles.sourceFields}>
          {Object.entries(source.exact_value).filter(([field]) => !['source_uri', 'tenant_id', 'site_id', 'timestamp'].includes(field))
            .map(([name, value]) => <div key={name}><dt>{name.replaceAll('_', ' ')}</dt><dd>{value === null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)}</dd></div>)}
        </dl>
        {source.source_uri.startsWith('https://') && <a className="text-action" href={source.source_uri} target="_blank" rel="noreferrer">
          Open original record <ArrowUpRight size={14} />
        </a>}
      </div>
    </details>)}
  </dialog>;
}

function ResidualChart({ residuals, open }: { residuals: Residual[]; open: (ids: string[]) => void }) {
  if (!residuals.length) return null;
  const mass = residuals.filter(row => row.measurement === 'mass_balance');
  const pressure = residuals.filter(row => row.measurement === 'pressure_agreement');
  return <section className={styles.panel} aria-labelledby="diag-residuals">
    <h3 id="diag-residuals">Equipment residuals</h3>
    {[{ label: 'Mass balance', data: mass }, { label: 'Pressure agreement', data: pressure }].map(({ label, data }) => {
      if (!data.length) return null;
      const max = Math.max(...data.flatMap(row => [Math.abs(row.observed), Math.abs(row.reference)]), 0.001);
      return <div className={styles.series} key={label}>
        <div className={styles.line}><h4>{label}</h4><span className={styles.muted}>{data[0].unit}</span></div>
        {data.map(row => <div className={styles.chartRow} key={row.timestamp}>
          <div className={styles.line}><time dateTime={row.timestamp}>{dateLabel(row.timestamp)} UTC</time>
            <strong>Δ {displayNumber(row.residual)} {row.unit}</strong></div>
          <div className={styles.chartBar}><span>Observed</span><div aria-hidden="true"><i style={{ width: `${100 * Math.abs(row.observed) / max}%` }} /></div><b>{displayNumber(row.observed)}</b></div>
          <div className={`${styles.chartBar} ${styles.baseline}`}><span>Reference</span><div aria-hidden="true"><i style={{ width: `${100 * Math.abs(row.reference) / max}%` }} /></div><b>{displayNumber(row.reference)}</b></div>
          <References ids={row.citation_ids} open={open} />
        </div>)}
      </div>;
    })}
  </section>;
}

export function DiagnosticEvidence({ packet, option }: { packet: EvidencePacket; option: ScopeOption }) {
  const [sources, setSources] = useState<string[] | null>(null);
  const posterior = packet.causal_posteriors;
  const hypotheses = posterior ? [
    { label: 'Phase I · Laboratory error', value: posterior.phase_i_lab },
    { label: 'Phase II · Process or material drift', value: posterior.phase_ii_process_material },
    { label: 'Unmodeled cause', value: posterior.unmodeled },
  ] : [];
  return <>
    <header className={styles.packetHead}>
      <div><p className={styles.kicker}>Evidence packet</p><h2>Batch {packet.batch_label}</h2></div>
      <div className={styles.badges}>
        <span className={styles.badge} data-tone={packet.decision_state === 'HARDWARE_FAULT_DETECTED' ? 'alert' : 'accent'}>{decisionLabels[packet.decision_state]}</span>
        <span className={styles.badge}>{packet.assay_out_of_spec ? 'Assay out of specification' : 'Assay within specification'}</span>
      </div>
    </header>
    <section className={styles.gate} aria-label="Equipment checks" data-state={packet.hardware_gate_result.state}>
      {packet.hardware_gate_result.state === 'HARDWARE_FAULT_DETECTED' ? <ShieldAlert size={20} aria-hidden /> : <Activity size={20} aria-hidden />}
      <div><strong>{gates[packet.hardware_gate_result.state]}</strong>
        {packet.physics_bypassed && <p>Attribution uses release assays, material certificates, and batch genealogy.</p>}
        {packet.hardware_gate_result.issues.map(issue => <p key={issue}>{issue}</p>)}
      </div>
      <References ids={packet.hardware_gate_result.citation_ids} open={setSources} />
    </section>
    <div className={styles.columns}>
      <div className={styles.stack}>
        <section className={styles.panel} aria-labelledby="diag-hypotheses">
          <div className={styles.line}><h3 id="diag-hypotheses">Competing explanations</h3>{posterior && <span className={styles.muted}>Model estimates</span>}</div>
          {posterior ? <div className={styles.hypotheses}>{hypotheses.map(({ label, value }) => (
            <div key={label}>
              <div className={styles.line}><span>{label}</span><strong>{percent(value)}</strong></div>
              <div className={styles.meter} aria-hidden="true"><span style={{ width: percent(value) }} /></div>
            </div>
          ))}</div> : <p className={styles.muted}>Attribution is unavailable for this packet.</p>}
        </section>
        <ResidualChart residuals={packet.physical_residuals} open={setSources} />
        <section className={styles.panel} aria-labelledby="diag-draft">
          <div className={styles.line}><h3 id="diag-draft">Investigation draft</h3><span className={styles.badge}>Source linked</span></div>
          <ul className={styles.draft}>{packet.draft.map(line => <li key={line.claim_id}>
            {line.text} <References ids={line.citation_ids} open={setSources} />
          </li>)}</ul>
          <button type="button" className="text-action" onClick={() => setSources(packet.source_citations.map(source => source.citation_id))}>
            Inspect all evidence <ChevronRight size={13} aria-hidden />
          </button>
        </section>
      </div>
      <div className={styles.stack}>
        <section className={`${styles.panel} ${styles.actionPanel}`} aria-labelledby="diag-next-check">
          <h3 id="diag-next-check">Verification checks</h3>
          {!packet.eig_recommended_tests.length && <p className={styles.muted}>No checks were recommended for this result.</p>}
          {packet.eig_recommended_tests.map((test, index) => <article className={styles.check} key={test.test_id}>
            {index === 0 && <p className={styles.kicker}>First check to review</p>}
            <h4>{test.title}</h4><p>{test.rationale}</p>
            <div className={styles.line}><span>{test.owner} · Requires QA authorization</span>
              {test.expected_information_bits !== null && <span title="Expected information gain under model assumptions">{test.expected_information_bits.toFixed(3)} bits</span>}
            </div>
          </article>)}
        </section>
        <ReviewPanel packet={packet} option={option} />
        {packet.sme_precedents.length > 0 && <section className={styles.panel} aria-label="Historical precedents">
          <h3>Historical precedents</h3>
          <span className={styles.badge}>Non-binding</span>
          <ul className={styles.draft}>{packet.sme_precedents.map((precedent, index) => (
            <li key={`${precedent.evidence_uri}-${index}`}>{outcomeLabels[precedent.outcome]} · {dateLabel(precedent.observed_at)} UTC
              {precedent.evidence_uri.startsWith('https://') && <> <a className="text-action" href={precedent.evidence_uri} target="_blank" rel="noreferrer">Open source</a></>}
            </li>
          ))}</ul>
        </section>}
      </div>
    </div>
    {sources && <SourceDialog sources={packet.source_citations.filter(source => sources.includes(source.citation_id))} close={() => setSources(null)} />}
  </>;
}

function ReviewPanel({ packet, option }: { packet: EvidencePacket; option: ScopeOption }) {
  const [state, setState] = useState<ReviewState | null>(null);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const query = `/packets/${packet.packet_id}/review?${scopeQuery(option.scope)}`;
  useEffect(() => {
    let active = true;
    diagnosticRequest<ReviewState>(query).then(value => { if (active) setState(value); })
      .catch(failure => { if (active) setError(errorMessage(failure)); });
    return () => { active = false; };
  }, [query]);

  async function submit(event: FormEvent<HTMLFormElement>, path: string, details: (form: FormData) => object, message: string) {
    event.preventDefault();
    setBusy(true);
    setError('');
    setStatus('');
    try {
      await diagnosticRequest(path, { scope: option.scope, packet_id: packet.packet_id, ...details(new FormData(event.currentTarget)) });
      setState(await diagnosticRequest<ReviewState>(query));
      setStatus(message);
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }

  return <section className={styles.panel} aria-labelledby="diag-review">
    <div className={styles.line}><h3 id="diag-review">QA review</h3><ClipboardCheck size={18} aria-hidden /></div>
    <p className={styles.muted}>Record review here and use the source quality system for disposition.</p>
    {state?.reviews.map((review, index) => <p className={styles.reviewRecord} key={index}>
      <Check size={15} aria-hidden /><span><strong>{review.decision === 'REVIEWED' ? 'Reviewed' : 'More evidence requested'}</strong> · {review.reason}</span>
    </p>)}
    {option.capabilities.qa_review && <details className={styles.disclosure}>
      <summary>Record QA sign-off</summary>
      <form className={styles.form} onSubmit={event => submit(event, '/review', form => ({
        decision: form.get('decision'), reason: form.get('reason'),
      }), 'QA review recorded.')}>
        <label>Decision<select name="decision" defaultValue="" required><option value="" disabled>Choose a review decision</option><option value="REVIEWED">Reviewed</option><option value="MORE_EVIDENCE_REQUESTED">More evidence requested</option></select></label>
        <label>Review rationale<textarea name="reason" maxLength={1000} required rows={2} /></label>
        <button disabled={busy} type="submit" className="chrome-button primary">Sign review</button>
      </form>
    </details>}
    {option.capabilities.log_outcome && packet.eig_recommended_tests.length > 0 && <details className={styles.disclosure}>
      <summary>Log physical check outcome</summary>
      <form className={styles.form} onSubmit={event => submit(event, '/outcomes', form => ({
        test_id: form.get('test'), outcome: form.get('outcome'), observed_at: new Date(String(form.get('observed'))).toISOString(),
        source_uri: form.get('source'), note: form.get('note') || null,
      }), 'Observation saved for QA review.')}>
        <label>Physical check<select name="test">{packet.eig_recommended_tests.map(test => <option key={test.test_id} value={test.test_id}>{test.title}</option>)}</select></label>
        <label>Observed outcome<select name="outcome" defaultValue="" required><option value="" disabled>Choose the observed result</option>{Object.entries(outcomeLabels).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label>Observation time (local)<input type="datetime-local" name="observed" required /></label>
        <label>Verification record URL<input type="url" name="source" required placeholder={option.synthetic ? 'synthetic://verification/check-01' : 'https://quality.example/record'} /></label>
        <label>SME note <span className={styles.muted}>(optional)</span><textarea name="note" rows={2} maxLength={1000} /></label>
        <button disabled={busy} type="submit" className="chrome-button primary">Save observation</button>
      </form>
    </details>}
    {state?.outcomes.map(outcome => <div className={styles.reviewRecord} key={outcome.outcome_id}>
      <div><strong>{outcomeLabels[outcome.outcome]}</strong>
        <p>{outcome.status === 'QA_VERIFIED' ? 'QA verified' : 'Awaiting QA verification'} · {dateLabel(outcome.observed_at)} UTC</p>
        {outcome.note && <p>{outcome.note}</p>}
        {outcome.source_uri.startsWith('https://') && <a className="text-action" href={outcome.source_uri} target="_blank" rel="noreferrer">Open verification record</a>}
        {outcome.status === 'PENDING_QA' && option.capabilities.qa_review && <form className={styles.form} onSubmit={event => submit(
          event, '/outcomes/approve', form => ({ outcome_id: outcome.outcome_id, reason: form.get('reason') }), 'Check outcome verified.',
        )}>
          <label>Verification rationale<input name="reason" maxLength={1000} required /></label>
          <button type="submit" disabled={busy} className="chrome-button">Verify outcome</button>
        </form>}
      </div>
    </div>)}
    {status && <p role="status" className={styles.success}>{status}</p>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
  </section>;
}
