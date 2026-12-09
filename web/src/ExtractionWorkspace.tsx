import { useEffect, useRef, useState, type FormEvent } from 'react';
import { ArrowLeft, ArrowRight, Check, ChevronRight, CircleAlert, Clock3, Download, FileScan, FileText, FlaskConical, Plus, ScanLine, Upload, X } from 'lucide-react';
import {
  downloadDocument, extractPage, listDocuments, loadExample, uploadDocument,
  type ExtractionDocument, type ExtractionWorkspace as WorkspaceData, type PageStatus,
} from './document-extraction-api';
import { PageReview, pageLabels } from './PageReview';

function documentStatus(doc: ExtractionDocument): PageStatus {
  if (doc.pages.every(page => page.status === 'verified')) return 'verified';
  for (const status of ['processing', 'failed', 'needs_review'] as const) {
    if (doc.pages.some(page => page.status === status)) return status;
  }
  return 'uploaded';
}

const dateLabel = (date: string) => new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(new Date(date));
const readableSize = (bytes: number) => bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.ceil(bytes / 1024)} KB`;
const errorText = (error: unknown) => error instanceof Error ? error.message : 'The request could not be completed.';

function Status({ status }: { status: PageStatus }) {
  return <span className={`dx-status dx-status-${status}`}><span aria-hidden="true" />{pageLabels[status]}</span>;
}

function UploadDialog({ workspace, close, uploaded }: {
  workspace: WorkspaceData; close: () => void; uploaded: (doc: ExtractionDocument) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [site, setSite] = useState<string | null>(workspace.upload_sites[0]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => { dialog.current?.showModal(); }, []);
  function choose(file: File | undefined) {
    if (!file) return;
    if (file.size > workspace.max_bytes) { setFile(null); setError(`Choose a file under ${readableSize(workspace.max_bytes)}.`); return; }
    setError('');
    setFile(file);
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file || busy) return;
    setBusy(true);
    try { uploaded(await uploadDocument(file, site)); }
    catch (err) { setError(errorText(err)); setBusy(false); }
  }
  return <dialog ref={dialog} className="dx-dialog" onCancel={event => { event.preventDefault(); if (!busy) close(); }}>
    <form onSubmit={submit}>
      <div className="dx-dialog-title"><div><h2>Upload a source document</h2><p>Use a scan, a photograph, or a PDF.</p></div>
        <button type="button" className="dx-icon" aria-label="Close upload" onClick={close} disabled={busy}><X size={18} /></button>
      </div>
      <label className="dx-drop" onDragOver={event => event.preventDefault()} onDrop={event => {
        event.preventDefault();
        if (!busy) choose(event.dataTransfer.files[0]);
      }}>
        <input type="file" accept=".pdf,.jpg,.jpeg,.png" disabled={busy} onChange={event => choose(event.target.files?.[0])} />
        <Upload size={22} /><strong>{file?.name ?? 'Choose a file or drop it here'}</strong>
        <span>{file ? readableSize(file.size) : `PDF up to ${workspace.max_pages} pages, PNG, or JPEG · ${readableSize(workspace.max_bytes)}`}</span>
      </label>
      {workspace.upload_sites.length > 1 ? <label className="dx-label">Site access
        <select value={site ?? ''} disabled={busy} onChange={event => setSite(event.target.value || null)}>
          {workspace.upload_sites.map(option => <option key={option ?? ''} value={option ?? ''}>{option ?? 'Organization-wide'}</option>)}
        </select>
      </label> : null}
      {error ? <p className="dx-inline-error" role="alert">{error}</p> : null}
      <footer><button type="button" className="dx-button" onClick={close} disabled={busy}>Cancel</button>
        <button className="dx-button dx-primary" disabled={!file || busy}><Upload size={16} />{busy ? 'Uploading…' : 'Upload document'}</button></footer>
    </form>
  </dialog>;
}

export function ExtractionWorkspace() {
  const [workspace, setWorkspace] = useState<WorkspaceData | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [upload, setUpload] = useState(false);
  const [activity, setActivity] = useState('');
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [dirty, setDirty] = useState(false);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let active = true;
    listDocuments().then(result => { if (active) setWorkspace(result); })
      .catch(err => { if (active) setError(errorText(err)); });
    return () => { active = false; };
  }, [refresh]);

  useEffect(() => {
    if (!dirty) return;
    const protect = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener('beforeunload', protect);
    return () => window.removeEventListener('beforeunload', protect);
  }, [dirty]);

  const doc = workspace?.documents.find(item => item.id === selected);
  const update = (current: ExtractionDocument) => setWorkspace(previous => previous ? {
    ...previous, documents: previous.documents.some(item => item.id === current.id)
      ? previous.documents.map(item => item.id === current.id ? current : item)
      : [current, ...previous.documents],
  } : previous);
  const switchPage = (next: number) => {
    if (next === page || (dirty && !window.confirm('Leave this page and discard the unsaved review?'))) return;
    setDirty(false);
    setPage(next);
    setError('');
  };
  function open(current: ExtractionDocument) {
    setSelected(current.id);
    setPage(current.pages.find(item => item.status === 'needs_review')?.number
      ?? current.pages.find(item => item.status !== 'verified')?.number ?? 1);
    setUpload(false);
    setError('');
    root.current?.closest('main')?.scrollTo(0, 0);
  }
  async function sample() {
    setActivity('Loading sample…');
    setError('');
    try {
      const current = await loadExample();
      update(current);
      open(current);
    } catch (err) { setError(errorText(err)); }
    finally { setActivity(''); }
  }
  async function runExtraction(current: ExtractionDocument) {
    setError('');
    for (const target of current.pages) {
      if (target.status === 'needs_review' || target.status === 'verified') continue;
      setActivity(`Extracting page ${target.number} of ${current.pages.length}…`);
      try {
        const next = await extractPage(current.id, target.number, 'extract');
        update(next);
        if (next.pages[target.number - 1].status === 'failed') break;
      } catch (err) {
        setError(errorText(err));
        setRefresh(value => value + 1);
        break;
      }
    }
    setActivity('');
  }
  async function download(current: ExtractionDocument, variant: 'source' | 'export') {
    setError('');
    try { await downloadDocument(current, variant); }
    catch (err) { setError(errorText(err)); }
  }

  const status = doc ? documentStatus(doc) : 'uploaded';
  const verified = doc?.pages.filter(item => item.status === 'verified').length ?? 0;
  const showDemo = workspace?.demo_available && workspace.upload_sites.includes(null);
  const canRun = doc?.can_extract && !doc.demo && workspace?.gemini.available
    && doc.pages.some(item => item.status !== 'needs_review' && item.status !== 'verified');
  return <div ref={root} className="workspace-page dx-workspace">
    <header className="page-heading">
      <div><h1>Document extraction</h1><p>Turn scans into structured records you can verify against the source.</p></div>
      <div className="page-heading-actions">{doc
        ? <button className="dx-button dx-primary" disabled={status !== 'verified' || !doc.can_export} onClick={() => void download(doc, 'export')}>
          <Download size={16} /> Export verified JSON
        </button>
        : workspace?.upload_sites.length
          ? <button className="dx-button dx-primary" onClick={() => setUpload(true)}><Upload size={16} /> Upload document</button>
          : null}</div>
    </header>
    {error ? <div className="dx-alert dx-error" role="alert"><CircleAlert size={17} />{error}
      <button className="dx-link" onClick={() => { setError(''); setRefresh(value => value + 1); }}>Refresh</button></div> : null}
    {!workspace ? !error ? <div className="dx-panel dx-empty" role="status">Loading documents…</div> : null
      : doc ? <>
        <button className="dx-back" disabled={Boolean(activity)} onClick={() => {
          if (dirty && !window.confirm('Leave this document and discard the unsaved review?')) return;
          setSelected(null); setDirty(false); setError('');
        }}><ArrowLeft size={15} /> All documents</button>
        <section className="dx-panel dx-document" aria-label="Document status">
          <div className="dx-document-main">
            <div className="dx-file-icon"><FileText size={22} /></div>
            <div className="dx-document-name"><h2>{doc.filename.replace(/\.[^.]+$/, '')}</h2>
              <p>{doc.pages.length} {doc.pages.length === 1 ? 'page' : 'pages'} <span>·</span> {readableSize(doc.size_bytes)}
                <span>·</span> {doc.demo ? 'Synthetic sample' : doc.site_id ?? 'Organization-wide'} <span>·</span> {dateLabel(doc.uploaded_at)}</p>
            </div>
            <Status status={status} />
            <button className="dx-button dx-original" onClick={() => void download(doc, 'source')}><Download size={15} /> Original</button>
          </div>
          <div className="dx-document-progress">
            <div className="dx-checkpoint"><Check size={15} /> Source saved</div>
            <ChevronRight size={14} />
            <div className="dx-checkpoint"><ScanLine size={15} /> {doc.pages.filter(item => ['needs_review', 'verified'].includes(item.status)).length}/{doc.pages.length} extracted</div>
            <ChevronRight size={14} />
            <div className="dx-checkpoint"><Check size={15} /> {verified}/{doc.pages.length} human verified</div>
            {canRun ? <button className="dx-button dx-primary dx-run" disabled={Boolean(activity)} onClick={() => void runExtraction(doc)}>
              <ScanLine size={15} />{doc.pages.every(item => item.status === 'uploaded') ? 'Extract with Gemini' : 'Resume extraction'}
            </button> : null}
          </div>
        </section>
        {activity ? <div className="dx-alert" role="status"><Clock3 size={17} />{activity}</div> : null}
        <PageReview key={`${doc.id}:${page}:${doc.pages[page - 1].revision ?? doc.pages[page - 1].status}`} document={doc} page={page}
          gemini={workspace.gemini} busy={Boolean(activity)} onPage={switchPage} onDirty={setDirty}
          onUpdate={update} onRefresh={() => setRefresh(value => value + 1)} />
      </> : <>
        <div className={`dx-alert${workspace.gemini.available ? '' : ' dx-alert-muted'}`}>
          <ScanLine size={18} /><div><strong>Gemini 3.8 Flash</strong>
            <p>{workspace.gemini.available
              ? `Ready for extraction · ${workspace.gemini.model}`
              : 'An API key is required for live extraction. Manual verification and the synthetic sample are available.'}</p>
          </div>
          {showDemo ? <button className="dx-button" disabled={Boolean(activity)} onClick={() => void sample()}>
            <FlaskConical size={15} />{activity || 'Open sample'}
          </button> : null}
        </div>
        <section className="dx-panel dx-queue">
          <header className="dx-panel-head"><div><h2>Source documents</h2><p>{workspace.documents.length ? 'Open a document to extract or review its pages.' : 'Uploaded documents and review status appear here.'}</p></div>
            {workspace.documents.length ? <strong>{workspace.documents.length}</strong> : null}</header>
          {workspace.documents.length ? <div className="dx-list">
            {workspace.documents.map(item => <button key={item.id} onClick={() => open(item)} className="dx-list-item">
              <span className="dx-file-icon"><FileText size={19} /></span>
              <span className="dx-list-name"><strong>{item.filename}</strong>
                <small>{item.pages.length} {item.pages.length === 1 ? 'page' : 'pages'} · {item.demo ? 'Synthetic sample' : item.site_id ?? 'Organization-wide'} · {dateLabel(item.uploaded_at)}</small></span>
              <Status status={documentStatus(item)} /><ArrowRight size={16} />
            </button>)}
          </div> : <div className="dx-empty"><div className="dx-empty-icon"><FileScan size={28} /></div>
            <h3>No documents yet</h3><p>Add a source PDF, scan, or photo to get started.</p>
            {workspace.upload_sites.length ? <button className="dx-button" onClick={() => setUpload(true)}><Plus size={16} /> Add a document</button> : null}
          </div>}
        </section>
      </>}
    {upload && workspace ? <UploadDialog workspace={workspace} close={() => setUpload(false)} uploaded={current => { update(current); open(current); }} /> : null}
  </div>;
}
