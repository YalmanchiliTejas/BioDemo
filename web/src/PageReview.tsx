import { useEffect, useState, type FormEvent } from 'react';
import { AlertTriangle, Check, ChevronLeft, ChevronRight, CircleAlert, Crosshair, FileText, Fingerprint, PenLine, Plus, RotateCw, ScanLine, ShieldCheck, X, ZoomIn, ZoomOut } from 'lucide-react';
import {
  extractPage, getPage, getPageImage, verifyPage, type Box, type ExtractionDocument, type FieldDecision,
  type FieldValue, type PageDetail, type PageStatus, type ProposedField,
} from './document-extraction-api';

export const pageLabels: Record<PageStatus, string> = {
  uploaded: 'Ready to extract', processing: 'Extracting', failed: 'Extraction failed',
  needs_review: 'Needs review', verified: 'Verified',
};

const emptyField: FieldValue = { field: '', value: '', unit: '', section: '', row_label: '' };
const fieldValue = ({ field, value, unit, section, row_label }: FieldValue): FieldValue => ({ field, value, unit, section, row_label });
const flagged = (entry: ProposedField) => entry.status !== 'legible' || entry.box === null;
const errorText = (error: unknown) => error instanceof Error ? error.message : 'The request could not be completed.';

function SourcePage({ doc, page, box }: { doc: ExtractionDocument; page: number; box: Box | null }) {
  const [image, setImage] = useState('');
  const [error, setError] = useState('');
  const [zoom, setZoom] = useState(1);
  const [attempt, setAttempt] = useState(0);
  const docId = doc.id;
  useEffect(() => {
    const controller = new AbortController();
    let objectUrl = '';
    getPageImage(docId, page, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setImage(objectUrl);
    }).catch(err => {
      if (!controller.signal.aborted) setError(errorText(err));
    });
    return () => { controller.abort(); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [docId, page, attempt]);
  return <section className="dx-panel dx-source" aria-label="Original source page">
    <header className="dx-panel-head">
      <div className="dx-panel-heading"><FileText size={17} /><h2>Source document</h2></div>
      <div className="dx-zoom">
        <button className="dx-icon" aria-label="Zoom out" disabled={zoom <= 1} onClick={() => setZoom(value => value - .25)}><ZoomOut size={16} /></button>
        <span>{Math.round(zoom * 100)}%</span>
        <button className="dx-icon" aria-label="Zoom in" disabled={zoom >= 2} onClick={() => setZoom(value => value + .25)}><ZoomIn size={16} /></button>
      </div>
    </header>
    <div className="dx-paper-stage">
      {image ? <div className="dx-paper" style={{ width: `${zoom * 100}%` }}>
        {/* The authenticated PNG is a local blob URL. Layout follows the original page ratio. */}
        <img src={image} alt={`Original source, page ${page} of ${doc.pages.length}`} />
        {box ? <div className="dx-source-box" aria-hidden="true" style={{
          top: `${box[0] / 10}%`, left: `${box[1] / 10}%`, height: `${(box[2] - box[0]) / 10}%`, width: `${(box[3] - box[1]) / 10}%`,
        }} /> : null}
      </div> : error ? <div className="dx-empty" role="alert"><p>{error}</p>
        <button className="dx-button" onClick={() => { setError(''); setAttempt(value => value + 1); }}><RotateCw size={15} /> Retry preview</button>
      </div> : <p className="dx-viewer-empty" role="status">Rendering the source page…</p>}
    </div>
    <details className="dx-provenance">
      <summary><Fingerprint size={15} /> Source provenance</summary>
      <div><strong>Original SHA-256</strong><code>{doc.source_sha256}</code>
        <strong>Uploaded by</strong><span>{doc.uploaded_by}</span></div>
    </details>
  </section>;
}

function FieldForm({ title, initial, close, save }: {
  title: string; initial: FieldValue; close: () => void; save: (value: FieldValue) => void;
}) {
  const [value, setValue] = useState(initial);
  const field = (key: keyof FieldValue, label: string, required = false) => <label className="dx-label">{label}
    <input required={required} maxLength={key === 'value' ? 1200 : 240} value={value[key]}
      onChange={event => setValue(previous => ({ ...previous, [key]: event.target.value }))} />
  </label>;
  function submit(event: FormEvent) {
    event.preventDefault();
    if (value.field.trim() && value.value.trim()) save(fieldValue(value));
  }
  return <form className="dx-edit" onSubmit={submit}>
    <h3>{title}</h3>
    <div className="dx-edit-grid">{field('field', 'Field', true)}{field('value', 'Source value', true)}{field('unit', 'Unit')}</div>
    <div className="dx-edit-grid dx-edit-context">{field('section', 'Section or table')}{field('row_label', 'Row label')}</div>
    <div className="dx-actions"><button className="dx-button" type="button" onClick={close}>Cancel</button>
      <button className="dx-button dx-primary">{title === 'Add a missed field' ? 'Add field' : 'Save correction'}</button></div>
  </form>;
}

interface ReviewProps {
  document: ExtractionDocument; page: number; gemini: { available: boolean; model: string }; busy: boolean;
  onPage: (next: number) => void; onDirty: (dirty: boolean) => void;
  onUpdate: (doc: ExtractionDocument) => void; onRefresh: () => void;
}

export function PageReview({ document: doc, page, gemini, busy, onPage, onDirty, onUpdate, onRefresh }: ReviewProps) {
  const [detail, setDetail] = useState<PageDetail | null>(null);
  const [selection, setSelection] = useState<number | null>(null);
  const [choices, setChoices] = useState<Record<number, FieldDecision>>({});
  const [extras, setExtras] = useState<FieldValue[]>([]);
  const [editor, setEditor] = useState<number | 'add' | null>(null);
  const [reason, setReason] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  const activePage = doc.pages[page - 1];
  const docId = doc.id;

  useEffect(() => {
    const controller = new AbortController();
    getPage(docId, page, controller.signal).then(data => {
      if (!controller.signal.aborted) setDetail(data);
    }).catch(err => {
      if (!controller.signal.aborted) setError(errorText(err));
    });
    return () => controller.abort();
  }, [docId, page, attempt]);

  const entries = detail?.entries ?? [];
  const active = entries.find(entry => entry.id === selection) ?? entries.find(flagged) ?? entries[0];
  const verifiedField = detail?.review?.fields.find(item => item.id === (selection ?? active?.id));
  const displayedBox = detail?.status === 'verified' ? verifiedField?.box : active?.box;
  const current = active ? choices[active.id] : undefined;
  const reviewed = Object.keys(choices).length;
  const attention = entries.filter(entry => flagged(entry) && !choices[entry.id]).length;
  const orderedEntries = [...entries.filter(flagged), ...entries.filter(entry => !flagged(entry))];
  const canReview = doc.can_review && detail?.status === 'needs_review';
  const canVerify = canReview && !saving && reviewed === entries.length && Boolean(reason.trim()) && editor === null;
  const pending = activePage.status === 'processing' && new Date(activePage.retry_at ?? 0).getTime() > Date.now();

  function decide(decision: FieldDecision['decision'], correction?: FieldValue) {
    if (!active) return;
    setChoices(previous => ({ ...previous, [active.id]: { id: active.id, decision, ...(correction ? { correction } : {}) } }));
    setEditor(null);
    onDirty(true);
  }
  async function process(mode: 'extract' | 'manual') {
    setSaving(true);
    setError('');
    try { onUpdate(await extractPage(docId, page, mode)); }
    catch (err) { setError(errorText(err)); }
    finally { setSaving(false); }
  }
  async function verify(event: FormEvent) {
    event.preventDefault();
    if (!canVerify || !detail?.revision) return;
    setSaving(true);
    setError('');
    try {
      const verified = await verifyPage(docId, page, detail.revision, Object.values(choices), extras, reason);
      onDirty(false);
      onUpdate(verified);
    } catch (err) { setError(errorText(err)); }
    finally { setSaving(false); }
  }

  return <>
    <nav className="dx-page-nav" aria-label="Source pages">
      <button className="dx-icon" aria-label="Previous page" disabled={page <= 1 || saving} onClick={() => onPage(page - 1)}><ChevronLeft size={17} /></button>
      <div className="dx-page-list">
        {doc.pages.map(item => <button className={`dx-page-chip ${item.number === page ? 'dx-page-active' : ''}`} key={item.number}
          aria-current={item.number === page ? 'page' : undefined} disabled={saving} onClick={() => onPage(item.number)}
          aria-label={`Page ${item.number}, ${pageLabels[item.status]}`}>
          <span className={`dx-page-dot dx-dot-${item.status}`} />{item.number}
        </button>)}
      </div>
      <button className="dx-icon" aria-label="Next page" disabled={page >= doc.pages.length || saving} onClick={() => onPage(page + 1)}><ChevronRight size={17} /></button>
      <span className="dx-page-count">Page {page} of {doc.pages.length}</span>
      <span className="dx-page-state">{pageLabels[activePage.status]}</span>
    </nav>
    <div className="dx-review-grid">
      <SourcePage doc={doc} page={page} box={displayedBox ?? null} />
      <section className="dx-panel dx-review" aria-label="Extraction review">
        <header className="dx-panel-head">
          <div className="dx-panel-heading"><ScanLine size={18} /><h2>{detail?.status === 'verified' ? 'Verified extraction' : 'Extraction review'}</h2></div>
          {detail?.method ? <span className="dx-engine">{detail.method === 'gemini' ? detail.model : detail.method === 'manual' ? 'Manual entry' : 'Demo extraction'}</span> : null}
        </header>
        {error ? <div className="dx-alert dx-error" role="alert"><CircleAlert size={17} />{error}
          <button className="dx-link" onClick={() => { setError(''); setAttempt(value => value + 1); onRefresh(); }}>Refresh</button></div> : null}
        {!detail ? !error ? <div className="dx-empty" role="status">Loading extracted fields…</div> : null
          : detail.status === 'verified' ? <>
            <div className="dx-verified"><ShieldCheck size={22} /><div><strong>Source page verified</strong>
              <p>Reviewed by {detail.review?.actor_id} · {detail.review?.at && new Date(detail.review.at).toLocaleString()}</p>
              <p>{detail.review?.reason}</p></div></div>
            <div className="dx-table-wrap"><table className="dx-table">
              <thead><tr><th scope="col">Field</th><th scope="col">Verified value</th><th scope="col">Decision</th></tr></thead>
              <tbody>{detail.review?.fields.map(item => {
                const original = entries.find(entry => entry.id === item.id);
                const value = item.fields;
                return <tr key={item.id} className={item.id === (selection ?? active?.id) ? 'dx-row-active' : ''}>
                  <td><button className="dx-field-name" onClick={() => setSelection(item.id)}>{value?.field ?? original?.field ?? 'Source field'}</button>
                    <small>{value?.row_label || original?.row_label || value?.section || original?.section}</small></td>
                  <td><strong>{value ? [value.value, value.unit].filter(Boolean).join(' ') : '—'}</strong>
                    {item.decision === 'correct' && original ? <small>Extracted as {original.value || 'unreadable'}</small> : null}</td>
                  <td className="dx-choice">{({ accept: 'Confirmed', correct: 'Corrected', exclude: 'Excluded', add: 'Added' })[item.decision]}</td>
                </tr>;
              })}</tbody>
            </table></div>
            {page < doc.pages.length ? <div className="dx-review-footer"><button className="dx-button" onClick={() => onPage(page + 1)}>Next source page <ChevronRight size={16} /></button></div> : null}
          </> : detail.status === 'needs_review' ? <>
            <div className="dx-review-progress"><span><strong>{reviewed} of {entries.length}</strong> extracted fields reviewed</span>
              {attention ? <span className="dx-attention"><AlertTriangle size={14} /> {attention} {attention === 1 ? 'field needs' : 'fields need'} attention</span> : null}
            </div>
            {detail.issues?.length ? <div className="dx-alert dx-warning"><AlertTriangle size={17} /><div><strong>Page coverage</strong>
              <ul>{detail.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul></div></div> : null}
            {active && editor === null ? <div className={`dx-inspect${flagged(active) && !current ? ' dx-inspect-flagged' : ''}`}>
              <div className="dx-inspect-label"><Crosshair size={15} /> <strong>{active.field}</strong>
                {active.row_label ? <span>{active.row_label}</span> : null}
                <span className="dx-method">{active.method}</span></div>
              <div className="dx-inspect-value">{current?.correction?.value ?? (active.value || 'Unreadable')} <span>{current?.correction?.unit ?? active.unit}</span></div>
              {active.note ? <p>{active.note}</p> : active.box === null ? <p>Source region unavailable. Check the full page.</p> : null}
              {canReview ? <div className="dx-actions">
                <button className="dx-button" aria-pressed={current?.decision === 'accept'} disabled={!active.value || saving}
                  onClick={() => decide('accept')}><Check size={15} /> Confirm</button>
                <button className="dx-button" aria-pressed={current?.decision === 'correct'} disabled={saving} onClick={() => { onDirty(true); setEditor(active.id); }}>
                  <PenLine size={14} /> Correct</button>
                <button className="dx-button" aria-pressed={current?.decision === 'exclude'} disabled={saving} onClick={() => decide('exclude')}>
                  <X size={15} /> Exclude</button>
              </div> : null}
            </div> : null}
            {editor === 'add' ? <FieldForm title="Add a missed field" initial={emptyField} close={() => setEditor(null)}
              save={value => { setExtras(previous => [...previous, value]); setEditor(null); onDirty(true); }} />
              : editor !== null && active ? <FieldForm title="Correct extracted field" initial={current?.correction ?? fieldValue(active)}
                close={() => setEditor(null)} save={value => decide('correct', value)} /> : null}
            {entries.length || extras.length ? <div className="dx-table-wrap"><table className="dx-table">
              <thead><tr><th scope="col">Source field</th><th scope="col">Value</th><th scope="col">Review</th></tr></thead>
              <tbody>{orderedEntries.map(entry => {
                const choice = choices[entry.id];
                return <tr key={entry.id} className={entry.id === active?.id ? 'dx-row-active' : ''}>
                  <td><button className="dx-field-name" aria-label={[entry.field, entry.row_label].filter(Boolean).join(', ')}
                    aria-pressed={entry.id === active?.id} disabled={editor !== null || saving}
                    onClick={() => setSelection(entry.id)}>{choice?.correction?.field ?? entry.field}</button>
                    <small>{entry.row_label || entry.section}</small></td>
                  <td><strong>{choice?.correction?.value ?? (entry.value || '—')}</strong> {choice?.correction?.unit ?? entry.unit}</td>
                  <td className={choice ? 'dx-choice' : flagged(entry) ? 'dx-attention' : 'dx-table-muted'}>
                    {choice ? ({ accept: 'Confirmed', correct: 'Corrected', exclude: 'Excluded' })[choice.decision] : flagged(entry) ? 'Check source' : 'Pending'}
                  </td>
                </tr>;
              })}{extras.map((extra, index) => <tr key={`extra-${index}`}>
                <td><strong>{extra.field}</strong><small>{extra.row_label || extra.section}</small></td>
                <td><strong>{extra.value}</strong> {extra.unit}</td>
                <td><button className="dx-icon" aria-label={`Remove ${extra.field}`} disabled={saving}
                  onClick={() => setExtras(items => items.filter((_, position) => position !== index))}><X size={14} /></button></td>
              </tr>)}</tbody>
            </table></div> : <div className="dx-empty dx-manual-empty"><p>{detail.method === 'manual' ? 'Add the values you read on this page.' : 'No labeled fields were extracted. Check the original for omissions.'}</p></div>}
            {canReview ? <form className="dx-review-footer" onSubmit={verify}>
              <div className="dx-footer-actions">
                <button type="button" className="dx-link" disabled={editor !== null || saving} onClick={() => { onDirty(true); setEditor('add'); }}><Plus size={15} /> Add missed field</button>
                {entries.some(entry => !flagged(entry) && !choices[entry.id]) ? <button type="button" className="dx-link" disabled={editor !== null || saving}
                  onClick={() => {
                    setChoices(previous => {
                      const next = { ...previous };
                      for (const entry of entries) {
                        if (!flagged(entry) && !next[entry.id]) next[entry.id] = { id: entry.id, decision: 'accept' };
                      }
                      return next;
                    });
                    onDirty(true);
                  }}>Confirm all legible fields</button> : null}
              </div>
              <label className="dx-label" htmlFor="dx-review-note">Review note
                <textarea id="dx-review-note" rows={2} maxLength={1200} value={reason} disabled={saving}
                  placeholder="Record what you checked and explain any edits or gaps."
                  onChange={event => { setReason(event.target.value); onDirty(true); }} required />
              </label>
              <div className="dx-footer-actions"><span>Verification applies to this extraction.</span>
                <button className="dx-button dx-primary" disabled={!canVerify}><ShieldCheck size={16} />{saving ? 'Verifying…' : 'Verify page'}</button></div>
            </form> : <div className="dx-review-footer dx-table-muted">A reviewer with approval permission can verify this page.</div>}
          </> : <div className="dx-empty dx-idle">
            <div className="dx-empty-icon"><ScanLine size={28} /></div>
            <h3>{pending || busy ? 'Extraction in progress' : pageLabels[detail.status]}</h3>
            <p>{detail.error ?? (pending || busy ? 'The page will be available when processing finishes.'
              : gemini.available ? 'Start extraction to send this source page to Gemini.'
              : 'Live extraction requires GEMINI_API_KEY on the backend.')}</p>
            <div className="dx-actions">
              {pending ? <button className="dx-button" onClick={() => { onRefresh(); setAttempt(value => value + 1); }}><RotateCw size={15} /> Refresh status</button> : null}
              {!pending && !busy && doc.can_extract && gemini.available ? <button className="dx-button dx-primary" disabled={saving}
                onClick={() => void process('extract')}><ScanLine size={15} />{saving ? 'Processing…' : 'Extract this page'}</button> : null}
              {!pending && !busy && doc.can_extract ? <button className="dx-button" disabled={saving}
                onClick={() => void process('manual')}><PenLine size={15} /> Transcribe manually</button> : null}
            </div>
          </div>}
      </section>
    </div>
  </>;
}
