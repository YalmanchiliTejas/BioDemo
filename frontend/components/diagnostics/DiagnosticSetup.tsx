'use client';

import { useEffect, useState, type FormEvent } from 'react';
import { Activity, Download, Gauge, Plug, ShieldCheck } from 'lucide-react';
import {
  diagnosticRequest, downloadAudit, scopeQuery,
  type AuditPackage, type EvidencePacket, type MappingEntry, type SandboxResult, type ScopeOption,
} from '@/lib/diagnostics-api';
import { errorMessage } from './DiagnosticEvidence';
import styles from './diagnostics.module.css';

export function SandboxView({ option }: { option: ScopeOption }) {
  const [result, setResult] = useState<SandboxResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function simulate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    setBusy(true); setError(''); setResult(null);
    try {
      setResult(await diagnosticRequest<SandboxResult>('/sandbox', {
        scope: option.scope,
        observed_change_kg: Number(data.get('observed')),
        inlet_change_kg: Number(data.get('inlet')),
        outlet_change_kg: Number(data.get('outlet')),
        tolerance_kg: Number(data.get('tolerance')),
      }));
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <div className={styles.columns}>
    <section className={styles.panel}>
      <div className={styles.line}><h2>Equipment scenario</h2><span className={styles.badge} data-tone="alert">Non-GMP sandbox</span></div>
      <p className={styles.muted}>Compare a measured mass change with recorded equipment totals before transferring an instrument check.</p>
      <form className={styles.form} onSubmit={simulate}>
        <div className={styles.fieldsGrid}>
          <label>Observed change (kg)<input name="observed" type="number" step="any" defaultValue={4.1} required /></label>
          <label>Inlet change (kg)<input name="inlet" type="number" min={0} max={1000} step="any" defaultValue={5} required /></label>
          <label>Outlet change (kg)<input name="outlet" type="number" min={0} max={1000} step="any" defaultValue={0.75} required /></label>
          <label>Check tolerance (kg)<input name="tolerance" type="number" min={0.001} max={50} step="any" defaultValue={0.5} required /></label>
        </div>
        <button type="submit" className="chrome-button primary" disabled={busy}><Activity size={15} />{busy ? 'Running…' : 'Run equipment scenario'}</button>
      </form>
      {error && <p role="alert" className={styles.error}>{error}</p>}
    </section>
    <section className={styles.panel} aria-live="polite">
      <h2>Mass balance</h2>
      {result ? <>
        <div className={styles.heroValue}>{result.residual_kg} <small>kg residual</small></div>
        <div className={styles.line}><span>Observed change</span><strong>{result.observed_kg} kg</strong></div>
        <div className={styles.line}><span>Expected change</span><strong>{result.reference_kg} kg</strong></div>
        <span className={styles.badge} data-tone={result.within_tolerance ? 'accent' : 'alert'}>
          {result.within_tolerance ? 'Within' : 'Exceeds'} {result.tolerance_kg} kg tolerance
        </span>
      </> : <p className={styles.emptyCompact}><Gauge size={22} aria-hidden />Run a scenario to see its mass balance.</p>}
    </section>
  </div>;
}

const channelLabels: Record<string, string> = {
  load_mass: 'Measured mass', inlet_total: 'Inlet totalizer', outlet_total: 'Outlet totalizer',
  primary_pressure: 'Primary pressure', reference_pressure: 'Reference pressure',
};
const initialMapping = JSON.stringify({
  mapping_version: 'v1',
  telemetry_tags: { TAG_402_PV: { channel: 'load_mass', input_unit: 'kg' } },
  lims_columns: { sample: 'sample_id', method: 'assay_type', result: 'value', uom: 'unit', lower: 'spec_low', upper: 'spec_high' },
  lims_units: { 'release-assay': '%' },
}, null, 2);

export function MappingView({ option, modelHash }: { option: ScopeOption; modelHash: string }) {
  const [entries, setEntries] = useState<MappingEntry[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const url = `/mappings?${scopeQuery(option.scope)}`;
  useEffect(() => {
    let active = true;
    diagnosticRequest<{ mappings: MappingEntry[] }>(url).then(result => { if (active) setEntries(result.mappings); })
      .catch(failure => { if (active) setError(errorMessage(failure)); });
    return () => { active = false; };
  }, [url]);
  async function change(path: string, values: () => object, message: string) {
    setBusy(true); setError(''); setStatus('');
    try {
      await diagnosticRequest(path, { scope: option.scope, ...values() });
      setEntries((await diagnosticRequest<{ mappings: MappingEntry[] }>(url)).mappings);
      setStatus(message);
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <section className={styles.panel}>
    <div className={styles.line}><h2>Site tags and assay columns</h2><Plug size={18} aria-hidden /></div>
    <p className={styles.muted}>QA approves a version before triage accepts its field names or units.</p>
    {entries === null && !error && <p role="status">Loading mapping versions…</p>}
    {entries?.length === 0 && <p>No mapping versions are registered for this product scope.</p>}
    {entries?.map(({ mapping, status: mappingStatus }) => <details key={mapping.mapping_version} className={styles.disclosure} open={entries.length === 1}>
      <summary>{mapping.mapping_version} <span className={styles.badge}>{mappingStatus === 'PENDING_QA' ? 'Awaiting QA' : mappingStatus === 'APPROVED_FIXTURE' ? 'Approved fixture' : 'QA approved'}</span></summary>
      <div className={styles.tableScroll}>
        <table className={styles.table}>
          <caption>Historian tags</caption>
          <thead><tr><th>Source tag</th><th>Measurement</th><th>Input unit</th></tr></thead>
          <tbody>{Object.entries(mapping.telemetry_tags).map(([tag, field]) => <tr key={tag}><td>{tag}</td><td>{channelLabels[field.channel]}</td><td>{field.input_unit}</td></tr>)}</tbody>
        </table>
        <table className={styles.table}>
          <caption>LIMS columns</caption>
          <thead><tr><th>Source column</th><th colSpan={2}>Canonical field</th></tr></thead>
          <tbody>{Object.entries(mapping.lims_columns).map(([source, target]) => <tr key={source}><td>{source}</td><td colSpan={2}>{target.replaceAll('_', ' ')}</td></tr>)}</tbody>
        </table>
      </div>
      <p className={styles.muted}>Assay units · {Object.entries(mapping.lims_units).map(([method, unit]) => `${method} (${unit})`).join(', ')}</p>
      {mappingStatus === 'PENDING_QA' && option.capabilities.qa_review && <button type="button" className="chrome-button primary" disabled={busy}
        onClick={() => change('/mappings/approve', () => ({ mapping_version: mapping.mapping_version }), 'Mapping approved.')}>Approve mapping</button>}
    </details>)}
    {!option.synthetic && option.capabilities.propose_mapping && <details className={styles.disclosure} open={!entries?.length}>
      <summary>Propose a mapping version</summary>
      <form className={styles.form} onSubmit={event => {
        event.preventDefault();
        const definition = new FormData(event.currentTarget).get('definition');
        void change('/mappings', () => ({ definition: JSON.parse(String(definition)) }), 'Mapping submitted for QA approval.');
      }}>
        <label>Mapping definition (JSON)<textarea name="definition" rows={9} spellCheck={false} defaultValue={initialMapping} required /></label>
        <button type="submit" disabled={busy} className="chrome-button primary">Validate and submit</button>
      </form>
    </details>}
    {!option.synthetic && <details className={styles.disclosure}>
      <summary>Connector configuration</summary>
      <p className={styles.muted}>Allowlisted unit operations · {option.unit_operations.join(', ')}</p>
      <details><summary>Frozen model SHA-256</summary><p className={styles.digest}>{modelHash}</p></details>
    </details>}
    {error && <p role="alert" className={styles.error}>{error}</p>}
    {status && <p role="status" className={styles.success}>{status}</p>}
  </section>;
}

const eventLabels: Record<string, string> = {
  TRIAGE_RECORDED: 'Triage packet saved', QA_REVIEW_RECORDED: 'QA review signed',
  CHECK_OUTCOME_RECORDED: 'Physical check logged', CHECK_OUTCOME_QA_VERIFIED: 'Check outcome verified',
  MAPPING_PROPOSED: 'Mapping proposed', MAPPING_APPROVED: 'Mapping approved',
  TOOL_ACCESS_GRANTED: 'Tool access granted', NARRATION_VERIFIED: 'Narration evaluated',
};

export function AuditView({ option, packet }: { option: ScopeOption; packet: EvidencePacket | null }) {
  const [data, setData] = useState<AuditPackage | null>(null);
  const [error, setError] = useState('');
  const [filter, setFilter] = useState('all');
  const [busy, setBusy] = useState(false);
  const query = scopeQuery(option.scope);
  const url = `/audit?${query}`;
  useEffect(() => {
    if (!option.capabilities.export) return;
    let active = true;
    diagnosticRequest<AuditPackage>(url).then(value => { if (active) setData(value); })
      .catch(failure => { if (active) setError(errorMessage(failure)); });
    return () => { active = false; };
  }, [url, option.capabilities.export]);
  async function download(format: 'json' | 'pdf') {
    setBusy(true); setError('');
    try { await downloadAudit(`${query}${packet ? `&packet_id=${packet.packet_id}` : ''}`, format); }
    catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  const entries = data?.audit_chain.entries ?? [];
  const events = entries.filter(entry => filter === 'all' || entry.action === filter).slice().reverse();
  return <section className={styles.panel}>
    <div className={styles.line}><h2>Validation support package</h2>
      {data && <span className={styles.badge} data-tone={data.audit_chain.integrity === 'VERIFIED' ? 'accent' : 'alert'}>
        <ShieldCheck size={14} /> {data.audit_chain.integrity === 'VERIFIED' ? 'Chain verified' : 'Integrity check failed'}
      </span>}
    </div>
    {option.capabilities.export ? <>
      <p className={styles.muted}>{packet ? `Export the scope audit chain and evidence for batch ${packet.batch_label}.` : 'Export the audit chain for this product scope.'}</p>
      <div className={styles.actions}>
        <button disabled={busy || !data} onClick={() => download('json')} type="button" className="chrome-button primary"><Download size={15} /> Export JSON</button>
        <button disabled={busy || !data} onClick={() => download('pdf')} type="button" className="chrome-button"><Download size={15} /> Export PDF</button>
      </div>
      <label className={styles.inlineLabel}>Event type<select value={filter} onChange={event => setFilter(event.target.value)}>
        <option value="all">All events</option>
        {Array.from(new Set(entries.map(entry => entry.action))).map(action => <option value={action} key={action}>{eventLabels[action] ?? action}</option>)}
      </select></label>
      {!data && !error && <p role="status">Loading the audit trail…</p>}
      {data && !events.length && <p className={styles.emptyCompact}>No events match this view.</p>}
      {events.length > 0 && <div className={styles.tableScroll}><table className={styles.table}>
        <thead><tr><th>Event</th><th>Recorded (UTC)</th><th>Chain entry</th></tr></thead>
        <tbody>{events.map(entry => <tr key={entry.sequence}>
          <td>{eventLabels[entry.action] ?? entry.action}</td>
          <td><time dateTime={entry.timestamp_utc}>{new Date(entry.timestamp_utc).toLocaleString(undefined, { timeZone: 'UTC' })}</time></td>
          <td>#{entry.sequence}</td>
        </tr>)}</tbody>
      </table></div>}
    </> : <p className={styles.muted}>Audit export requires an authorized site reviewer.</p>}
    {error && <p className={styles.error} role="alert">{error}</p>}
  </section>;
}
