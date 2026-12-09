const ROOT = '/v1/document-extraction';
export type PageStatus = 'uploaded' | 'processing' | 'failed' | 'needs_review' | 'verified';
export type PageSummary = { number: number; status: PageStatus; revision?: number; field_count?: number; attention?: number; retry_at?: string | null };
export type ExtractionDocument = {
  id: string; filename: string; source_sha256: string; mime: string; size_bytes: number;
  site_id: string | null; uploaded_at: string; uploaded_by: string; demo: boolean; revision: number;
  pages: PageSummary[]; can_extract: boolean; can_review: boolean; can_export: boolean;
};
export type ExtractionWorkspace = {
  documents: ExtractionDocument[]; upload_sites: (string | null)[]; demo_available: boolean;
  max_bytes: number; max_pages: number; gemini: { available: boolean; model: string };
};
export type FieldValue = { field: string; value: string; unit: string; section: string; row_label: string };
export type Box = [number, number, number, number];
export type ProposedField = FieldValue & {
  id: number; method: 'printed' | 'handwritten' | 'mixed'; status: 'legible' | 'ambiguous' | 'unreadable';
  note: string; box: Box | null;
};
export type FieldDecision = { id: number; decision: 'accept' | 'correct' | 'exclude'; correction?: FieldValue };
export type ReviewField = { id: number; decision: FieldDecision['decision'] | 'add'; fields: FieldValue | null; box: Box | null };
export type PageDetail = {
  status: PageStatus; revision?: number; error?: string; retry_at?: string;
  method?: 'gemini' | 'manual' | 'demonstration'; model?: string; prompt_version?: string;
  entries?: ProposedField[]; issues?: string[];
  review?: { actor_id: string; at: string; reason: string; fields: ReviewField[] };
};

async function request(path = '', options?: RequestInit) {
  const response = await fetch(`${ROOT}${path}`, {
    ...options, cache: 'no-store',
  });
  if (response.status === 401) throw new Error('Session expired. Reload the page to sign in again.');
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const message = Array.isArray(data.detail) ? data.detail[0]?.msg : data.detail;
    throw new Error(typeof message === 'string' ? message : 'Could not load document extraction.');
  }
  return response;
}

function json<T>(path = '', options?: RequestInit): Promise<T> {
  return request(path, options).then(response => response.json());
}

const pagePath = (id: string, page: number) => `/${encodeURIComponent(id)}/pages/${page}`;
export const listDocuments = () => json<ExtractionWorkspace>();
export const loadExample = () => json<ExtractionDocument>('/demo', { method: 'POST' });
export const uploadDocument = (file: File, site: string | null) => json<ExtractionDocument>(
  `?${new URLSearchParams({ filename: file.name, ...(site ? { site } : {}) })}`,
  { method: 'POST', body: file, headers: { 'Content-Type': 'application/octet-stream' } },
);
export const getPage = (id: string, page: number, signal: AbortSignal) => json<PageDetail>(pagePath(id, page), { signal });
export const getPageImage = (id: string, page: number, signal: AbortSignal) =>
  request(`${pagePath(id, page)}/image`, { signal }).then(response => response.blob());
export const extractPage = (id: string, page: number, mode: 'extract' | 'manual') =>
  json<ExtractionDocument>(`${pagePath(id, page)}/${mode}`, { method: 'POST' });
export const verifyPage = (id: string, page: number, expected_revision: number, decisions: FieldDecision[],
  additions: FieldValue[], reason: string) => json<ExtractionDocument>(`${pagePath(id, page)}/review`, {
  method: 'POST', headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ expected_revision, decisions, additions, reason }),
});

export async function downloadDocument(doc: ExtractionDocument, variant: 'source' | 'export') {
  const response = await request(`/${encodeURIComponent(doc.id)}/${variant}`);
  const blob = variant === 'export'
    ? new Blob([JSON.stringify(await response.json(), null, 2)], { type: 'application/json' })
    : await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = variant === 'export' ? `${doc.filename.replace(/\.[^.]+$/, '')}.verified.json` : doc.filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}
