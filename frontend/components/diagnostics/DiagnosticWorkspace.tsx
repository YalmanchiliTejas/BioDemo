'use client';

import { useEffect, useState, type FormEvent } from 'react';
import { ArrowRight, ClipboardList, FileSearch, FlaskConical, History, Play, ScrollText, SlidersHorizontal } from 'lucide-react';
import { WorkspacePageHeader } from '@/components/shell/WorkspacePageHeader';
import {
  decisionLabels, diagnosticRequest, scopeQuery, type Catalog, type EvidencePacket, type PacketSummary, type ScopeOption,
} from '@/lib/diagnostics-api';
import { DiagnosticEvidence, errorMessage } from './DiagnosticEvidence';
import { AuditView, MappingView, SandboxView } from './DiagnosticSetup';
import styles from './diagnostics.module.css';

const views = [
  { id: 'triage', label: 'Triage', icon: ClipboardList },
  { id: 'sandbox', label: 'MSAT sandbox', icon: FlaskConical },
  { id: 'mapping', label: 'Data mapping', icon: SlidersHorizontal },
  { id: 'audit', label: 'Audit & export', icon: ScrollText },
] as const;
type View = (typeof views)[number]['id'];

export function DiagnosticWorkspace() {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState(0);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true;
    diagnosticRequest<Catalog>('/scopes').then(value => {
      if (active) { setCatalog(value); setError(''); }
    }).catch(failure => { if (active) setError(errorMessage(failure)); });
    return () => { active = false; };
  }, [retry]);
  const option = catalog?.scopes[selected];
  return <div className={`workspace-page ${styles.root}`}>
    <WorkspacePageHeader title="OOS & deviation triage" description="Review an assay result, trace its evidence, and decide which physical check to run next."
      actions={option ? <label className={styles.inlineLabel}>Product scope
        {catalog.scopes.length > 1 ? <select value={selected} onChange={event => setSelected(Number(event.target.value))}>
          {catalog.scopes.map((item, index) => <option value={index} key={scopeQuery(item.scope)}>{item.site_label} / {item.product_label}</option>)}
        </select> : <strong>{option.product_label}</strong>}
      </label> : undefined} />
    {error && <div className={styles.panel}><p className={styles.error} role="alert">{error}</p>
      <button className="chrome-button" type="button" onClick={() => { setError(''); setRetry(value => value + 1); }}>Retry</button>
    </div>}
    {!error && !catalog && <p role="status" className={styles.panel}>Loading diagnostic scopes…</p>}
    {catalog && !option && <section className={styles.panel}>
      <h2>No diagnostic scope available</h2><p className={styles.muted}>Your organization can enroll a site and product scope and assign access.</p>
    </section>}
    {option && catalog && <ScopedWorkspace key={scopeQuery(option.scope)} option={option} catalog={catalog} />}
  </div>;
}

function ScopedWorkspace({ option, catalog }: { option: ScopeOption; catalog: Catalog }) {
  const [view, setView] = useState<View>('triage');
  const [packet, setPacket] = useState<EvidencePacket | null>(null);
  return <>
    <div className={styles.navigation}>
      <nav aria-label="Diagnostic workspace views">
        {views.filter(item => item.id !== 'sandbox' || option.allowed_modes.includes('MSAT_SANDBOX')).map(({ id, label, icon: Icon }) => <button key={id} type="button" aria-current={view === id ? 'page' : undefined}
          onClick={() => setView(id)}><Icon size={17} aria-hidden />{label}</button>)}
      </nav>
      <span className={styles.badge}>{option.synthetic ? 'Synthetic evaluation' : 'Site qualification required'}</span>
    </div>
    {view === 'triage' && <TriageView option={option} catalog={catalog} packet={packet} setPacket={setPacket} />}
    {view === 'sandbox' && <SandboxView option={option} />}
    {view === 'mapping' && <MappingView option={option} modelHash={catalog.model_artifact_hash} />}
    {view === 'audit' && <AuditView option={option} packet={packet} />}
  </>;
}

function TriageView({ option, catalog, packet, setPacket }: {
  option: ScopeOption; catalog: Catalog; packet: EvidencePacket | null; setPacket: (packet: EvidencePacket) => void;
}) {
  const [scenario, setScenario] = useState(catalog.scenarios[0]?.key ?? '');
  const [history, setHistory] = useState<PacketSummary[]>([]);
  const [error, setError] = useState('');
  const [historyError, setHistoryError] = useState('');
  const [busy, setBusy] = useState(false);
  const query = scopeQuery(option.scope);
  const historyPath = `/packets?${query}`;
  useEffect(() => {
    let active = true;
    diagnosticRequest<PacketSummary[]>(historyPath).then(value => { if (active) setHistory(value); })
      .catch(failure => { if (active) setHistoryError(errorMessage(failure)); });
    return () => { active = false; };
  }, [historyPath]);

  async function open(run: () => Promise<EvidencePacket>, refresh = false) {
    setBusy(true); setError('');
    try {
      setPacket(await run());
      if (refresh) {
        try { setHistory(await diagnosticRequest<PacketSummary[]>(historyPath)); setHistoryError(''); }
        catch (failure) { setHistoryError(errorMessage(failure)); }
      }
    } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  function intake(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const upload = new FormData(event.currentTarget).get('intake');
    if (!(upload instanceof File) || upload.size > 2_000_000) {
      setError('Choose a diagnostic JSON file under 2 MB.');
      return;
    }
    void open(async () => {
      const data = JSON.parse(await upload.text());
      if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('Upload a diagnostic JSON object.');
      return diagnosticRequest('/triage', { ...data, scope: option.scope, expected_model_hash: catalog.model_artifact_hash });
    }, true);
  }
  return <div className={styles.stack}>
    <section className={styles.intake} aria-labelledby="diag-intake">
      <div className={styles.intakeTitle}><div className={styles.icon}><FileSearch size={21} aria-hidden /></div>
        <div><h2 id="diag-intake">{option.synthetic ? 'Run a sample investigation' : 'Start an investigation'}</h2>
          <p>{option.synthetic ? option.site_label : 'Upload evidence prepared with a QA-approved mapping.'}</p></div>
      </div>
      {option.synthetic ? <form className={styles.actions} onSubmit={event => {
        event.preventDefault();
        void open(() => diagnosticRequest('/demo', { scope: option.scope, scenario }), true);
      }}>
        <label className={styles.inlineLabel}>Sample case<select value={scenario} onChange={event => setScenario(event.target.value)}>
          {catalog.scenarios.map(item => <option value={item.key} key={item.key}>{item.label}</option>)}
        </select></label>
        <button className="chrome-button primary" type="submit" disabled={busy || !scenario || !option.capabilities.run}><Play size={14} />{busy ? 'Working…' : 'Run triage'}</button>
      </form> : <form className={styles.actions} onSubmit={intake}>
        <label className={styles.inlineLabel}>Evidence JSON<input name="intake" type="file" accept=".json,application/json" required /></label>
        <button className="chrome-button primary" type="submit" disabled={busy || !option.capabilities.run}>{busy ? 'Working…' : 'Run triage'}<ArrowRight size={15} /></button>
      </form>}
      {error && <p className={styles.error} role="alert">{error}</p>}
    </section>
    {packet
      ? <DiagnosticEvidence key={packet.packet_id} packet={packet} option={option} />
      : <section className={styles.empty}>
        <FileSearch size={28} aria-hidden />
        <h2>Evidence and next checks appear here</h2>
        <p>Run triage or open a saved packet to review the result.</p>
      </section>}
    <section className={styles.panel} aria-labelledby="diag-saved">
      <div className={styles.line}><h2 id="diag-saved">Saved packets</h2><History size={18} aria-hidden /></div>
      {historyError && <p role="alert" className={styles.error}>{historyError}</p>}
      {!history.length && !historyError && <p className={styles.muted}>No saved packets in this product scope.</p>}
      <ul className={styles.history}>{history.map(item => <li key={item.packet_id}>
        <button type="button" disabled={busy} onClick={() => open(() => diagnosticRequest(`/packets/${item.packet_id}?${query}`))}>
          <strong>Batch {item.batch_label}</strong><span>{decisionLabels[item.decision_state]}</span>
          <time dateTime={item.recorded_at}>{new Date(item.recorded_at).toLocaleDateString()}</time><ArrowRight size={15} aria-hidden />
        </button>
      </li>)}</ul>
    </section>
  </div>;
}
