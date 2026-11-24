/** Typed API client. All backend calls go through apiFetch so auth is never forgotten. */

export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL ?? 'http://127.0.0.1:8000';

const TOKEN_KEY = 'auth_token';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export function getToken(): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  if (typeof window === 'undefined') return;
  try {
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* storage unavailable: caller must re-authenticate */
  }
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const token = getToken();
  const headers = new Headers(init.headers);
  if (token) headers.set('Authorization', `Bearer ${token}`);
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  // A request that never answers must not freeze the page: give up after a generous limit (uploads are slow).
  const controller = new AbortController();
  const limitMs = init.body instanceof FormData ? 30 * 60_000 : 2 * 60_000;
  const timer = setTimeout(() => controller.abort(), limitMs);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/v1${path}`, { signal: controller.signal, ...init, headers });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw new ApiError(0, 'The server took too long to answer. Try again in a moment.');
    }
    throw new ApiError(0, 'Cannot reach the API server.');
  } finally {
    clearTimeout(timer);
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body?.detail === 'string') detail = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail || `Request failed (${res.status})`);
  }
  return (await res.json()) as T;
}

/* ---------- DTOs (mirror backend Pydantic models) ---------- */

export interface Citation {
  file_name: string;
  page_no?: number;
  sheet?: string;
  row?: number;
}

export interface CitedAnswer {
  query: string;
  answer: string;
  citations: Citation[];
  is_grounded: boolean;
  method?: 'structured_sql' | 'retrieval';
  note?: string | null;
  scope?: string | null; // which files / imports the answer was limited to
}

/** What a question runs over: chosen files and workbook batches (empty = all data). */
export interface KnowledgeScope {
  file_ids: string[];
  batch_ids: string[];
}

export interface ScopeOption {
  kind: 'file' | 'batch';
  id: string;
  label: string;
  detail: string;
}

export function queryKnowledge(query: string, topK = 5, scope?: KnowledgeScope): Promise<CitedAnswer> {
  const hasScope = scope && (scope.file_ids.length || scope.batch_ids.length);
  return apiFetch<CitedAnswer>('/knowledge/query', {
    method: 'POST',
    body: JSON.stringify({ query, top_k: topK, ...(hasScope ? { scope } : {}) }),
  });
}

export const searchScopeOptions = (q: string, offset = 0) =>
  apiFetch<ScopeOption[]>(
    `/knowledge/scope-options?q=${encodeURIComponent(q)}&limit=20&offset=${offset}`,
  );

/* ---------- Auth ---------- */

export interface AuthResponse {
  access_token: string;
  user_id: string;
  tenant_id: string;
  tenant_name: string;
  role: string;
}

const SESSION_KEY = 'auth_session';

export function getSession(): Omit<AuthResponse, 'access_token'> | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = window.localStorage.getItem(SESSION_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function storeSession(res: AuthResponse): void {
  setToken(res.access_token);
  try {
    const { access_token: _omit, ...rest } = res;
    void _omit;
    window.localStorage.setItem(SESSION_KEY, JSON.stringify(rest));
  } catch {
    /* storage unavailable */
  }
}

export function logout(): void {
  setToken(null);
  try {
    window.localStorage.removeItem(SESSION_KEY);
  } catch {
    /* ignore */
  }
}

export async function login(
  tenant_slug: string,
  email: string,
  password: string,
): Promise<AuthResponse> {
  const res = await apiFetch<AuthResponse>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ tenant_slug, email, password }),
  });
  storeSession(res);
  return res;
}

export async function registerTenant(input: {
  company_name: string;
  slug: string;
  admin_name: string;
  admin_email: string;
  admin_password: string;
}): Promise<AuthResponse> {
  const res = await apiFetch<AuthResponse>('/auth/register-tenant', {
    method: 'POST',
    body: JSON.stringify(input),
  });
  storeSession(res);
  return res;
}

/* ---------- Import jobs ---------- */

export interface JobFile {
  id: string;
  file_name: string;
  file_size_bytes: number;
  mime_type: string;
  quarantine_status: string;
  sha256_hash: string;
}

export interface JobQuality {
  total: number;
  valid: number;
  warning: number;
  critical: number;
  score_percent: number;
}

export interface ImportJob {
  id: string;
  title: string;
  import_mode: 'DELTA' | 'FULL_SNAPSHOT';
  status: string;
  error_message: string | null;
  files: JobFile[];
  quality: JobQuality | null;
  // progress and result of long steps, filled in while the server works
  rows_processed?: number | null;
  commit_included?: number | null;
  commit_progress?: { after_row: number; created: number; updated: number; unchanged: number } | null;
  commit?: { created: number; updated: number; unchanged: number; retired: number; warning_records: number } | null;
}

export const createJob = (title: string, import_mode: string) =>
  apiFetch<ImportJob>('/projects/jobs', {
    method: 'POST',
    body: JSON.stringify({ title, import_mode }),
  });

export const listJobs = () => apiFetch<ImportJob[]>('/projects/jobs');
export const getJob = (id: string) => apiFetch<ImportJob>(`/projects/jobs/${id}`);

export const removeJobFile = (jobId: string, fileId: string) =>
  apiFetch<{ status: string }>(`/projects/jobs/${jobId}/files/${fileId}`, { method: 'DELETE' });

export function uploadFile(jobId: string, file: File) {
  const form = new FormData();
  form.append('file', file);
  return apiFetch<JobFile>(`/projects/jobs/${jobId}/upload`, { method: 'POST', body: form });
}

/** One table found in the workbook (a sheet can hold several; titles, totals and notes are left out). */
export interface SheetAnalysis {
  sheet_name: string;
  headers: string[];
  total_rows: number;
  preview_rows: Record<string, unknown>[];
  table_id: string;
  label: string;
  kind: 'records' | 'document' | 'ignored';
  selected: boolean;
  hidden: boolean;
  reasons: string[];
  skipped: { row: number; reason: string }[];
  region: Record<string, unknown> | null;
  column_samples: Record<string, string[]>;
}

export interface FormulaCell {
  cell: string;
  expression: string;
  cached_value: string | null;
}

export interface JobAnalysis {
  file_id: string;
  file_name: string;
  sheets: SheetAnalysis[];
  has_formulas: boolean;
  formulas: FormulaCell[];
  preset_table_id: string | null;
  batch_id: string | null;
  split_table_ids: string[];
}

export const analyzeJob = (id: string) => apiFetch<JobAnalysis>(`/projects/jobs/${id}/analysis`);

export const splitTables = (id: string, tableIds: string[]) =>
  apiFetch<{ batch_id: string; jobs: { id: string; title: string; table_id: string }[] }>(
    `/projects/jobs/${id}/split-tables`,
    { method: 'POST', body: JSON.stringify({ table_ids: tableIds }) },
  );

export interface DryRunResult {
  rows_checked: number;
  fields: { source_column: string; field_name: string; failed: number; share: number; examples: { row: number; value: unknown; message: string }[] }[];
  warnings: string[];
}

export const dryRunJob = (
  id: string,
  body: { schema_id: string; mapping: Record<string, string>; sheet_name: string | null; region?: Record<string, unknown> | null },
) => apiFetch<DryRunResult>(`/projects/jobs/${id}/dry-run`, { method: 'POST', body: JSON.stringify(body) });

export const processJob = (
  id: string,
  body: {
    schema_id: string;
    mapping: Record<string, string>;
    sheet_name: string | null;
    region?: Record<string, unknown> | null;
  },
) =>
  apiFetch<ImportJob>(`/projects/jobs/${id}/process`, {
    method: 'POST',
    body: JSON.stringify(body),
  });

/* ---------- Schemas & mapping ---------- */

export interface SchemaField {
  field_name: string;
  data_type: string;
  is_required: boolean;
  is_key: boolean;
  min_value?: string | null;
  references_schema?: string | null;
  references_field?: string | null;
}

export interface SchemaInfo {
  id: string;
  name: string;
  description: string | null;
  version: number;
  fields: SchemaField[];
}

export const listSchemas = () => apiFetch<SchemaInfo[]>('/schemas');

export interface MappingCandidate {
  source_column: string;
  target_field: string | null;
  confidence: number;
  is_ambiguous: boolean;
  ambiguity_options: string[];
  reasoning: string;
  references_schema?: string | null;
  references_field?: string | null;
}

export const suggestMapping = (
  schema_id: string,
  source_headers: string[],
  sample_rows: Record<string, unknown>[] = [],
) =>
  apiFetch<{ mappings: MappingCandidate[]; requires_user_disambiguation: boolean }>(
    '/schemas/suggest-mapping',
    { method: 'POST', body: JSON.stringify({ schema_id, source_headers, sample_rows }) },
  );

export interface SchemaMatch {
  schema_id: string;
  schema_name: string;
  matched_fields: number;
  required_missing: string[];
  score: number;
}

export const suggestSchema = (source_headers: string[], sample_rows: Record<string, unknown>[] = []) =>
  apiFetch<SchemaMatch[]>('/schemas/suggest-schema', {
    method: 'POST',
    body: JSON.stringify({ source_headers, sample_rows }),
  });

export interface RuleSuggestion {
  field_name: string;
  changes: Record<string, string | number>;
  reasons: string[];
}

export const suggestRules = (schemaId: string, field_names: string[]) =>
  apiFetch<RuleSuggestion[]>(`/schemas/${schemaId}/suggest-rules`, {
    method: 'POST',
    body: JSON.stringify({ field_names }),
  });

export interface PolicyRule {
  field_name: string;
  rule: 'min_value' | 'max_value' | 'allowed_values';
  value: string | string[];
  file_name: string;
  page_no: number | null;
  quote: string;
}

/** Limits the company's published documents state for these fields (quotes verified server side). */
export const suggestPolicyRules = (schemaId: string, field_names: string[]) =>
  apiFetch<PolicyRule[]>(`/schemas/${schemaId}/suggest-policy-rules`, {
    method: 'POST',
    body: JSON.stringify({ field_names }),
  });

/** Accepted name-based and document-based rules, merged per field, saved on the schema. */
export const applyRules = (schemaId: string, rules: RuleSuggestion[], policy: PolicyRule[] = []) => {
  const byField = new Map<string, Record<string, unknown>>();
  const entry = (name: string) => {
    if (!byField.has(name)) byField.set(name, { field_name: name });
    return byField.get(name)!;
  };
  for (const r of rules) Object.assign(entry(r.field_name), r.changes);
  for (const p of policy) {
    const e = entry(p.field_name);
    e[p.rule] = p.value;
    e.sources = {
      ...((e.sources as Record<string, unknown>) ?? {}),
      [p.rule]: { file_name: p.file_name, page_no: p.page_no, quote: p.quote },
    };
  }
  return apiFetch<{ applied: number }>(`/schemas/${schemaId}/apply-rules`, {
    method: 'POST',
    body: JSON.stringify({ rules: [...byField.values()] }),
  });
};

export interface NewColumn {
  source_column: string;
  sample_values: string[];
  references_schema?: string;
  references_field?: string;
}

export const extendSchema = (schemaId: string, columns: NewColumn[]) =>
  apiFetch<{ source_column: string; field_name: string; data_type: string; note?: string | null }[]>(
    `/schemas/${schemaId}/extend`,
    { method: 'POST', body: JSON.stringify({ columns }) },
  );

export const schemaFromFile = (name: string, columns: NewColumn[]) =>
  apiFetch<SchemaInfo>('/schemas/from-file', { method: 'POST', body: JSON.stringify({ name, columns }) });

/* ---------- Staging & approval ---------- */

export interface ValidationIssue {
  field_name: string;
  message: string;
  severity: 'CRITICAL' | 'WARNING';
  error_type: string;
  rejected_value?: unknown;
}

export type StagingStatus = 'VALID' | 'WARNING' | 'CRITICAL_ERROR' | 'EXCLUDED';

export interface StagingRecord {
  id: string;
  row_index: number;
  raw_payload?: Record<string, unknown>; // only on a single-record fetch
  normalized_payload: Record<string, unknown>;
  provenance_pointer?: Record<string, unknown>; // only on a single-record fetch
  validation_status: StagingStatus;
  validation_errors: ValidationIssue[] | null;
}

export interface StagingPage {
  total: number;
  items: StagingRecord[];
  next_after: number | null;
}

export interface StagingSummary {
  total: number;
  valid: number;
  warning: number;
  critical: number;
  excluded: number;
  columns: string[];
}

/** Live counts by status; cheap at any size (one grouped query on the server). */
export const getStagingSummary = (jobId: string) => apiFetch<StagingSummary>(`/staging/${jobId}/summary`);

/** One page (default 50 rows) of staging records, oldest row first; pass next_after back as afterRow. */
export const listStagingPage = (
  jobId: string,
  opts: { status?: StagingStatus; limit?: number; afterRow?: number | null } = {},
) => {
  const q = new URLSearchParams();
  if (opts.status) q.set('status', opts.status);
  q.set('limit', String(opts.limit ?? 50));
  if (opts.afterRow != null) q.set('after_row', String(opts.afterRow));
  return apiFetch<StagingPage>(`/staging/${jobId}/records?${q.toString()}`);
};

export interface DuplicateReport {
  groups: number;
  extra_rows: number;
  identical_groups: number;
  identical_extra_rows: number;
  conflicting_groups: number;
  suggestion: string;
}

/** Duplicate business keys in this import, split into exact copies and conflicting ones. */
export const getDuplicates = (jobId: string) => apiFetch<DuplicateReport>(`/staging/${jobId}/duplicates`);

/** Keep the first/last row per duplicated key and exclude the rest (audited per row on the server). */
export const resolveDuplicates = (
  jobId: string,
  keep: 'first' | 'last',
  scope: 'identical' | 'all',
  reason: string,
) =>
  apiFetch<{ affected: number }>(`/staging/${jobId}/resolve-duplicates`, {
    method: 'POST',
    body: JSON.stringify({ keep, scope, reason }),
  });

/** Leave out every record of one status in one request (audited per record on the server). */
export const bulkExclude = (jobId: string, status: 'CRITICAL_ERROR' | 'WARNING', reason: string) =>
  apiFetch<{ affected: number }>(`/staging/${jobId}/bulk-exclude`, {
    method: 'POST',
    body: JSON.stringify({ status, reason }),
  });

export const bulkRestore = (jobId: string, reason: string) =>
  apiFetch<{ affected: number }>(`/staging/${jobId}/bulk-restore`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });

export const correctRecord = (
  jobId: string,
  recordId: string,
  field_name: string,
  corrected_value: string,
  reason?: string,
) =>
  apiFetch<StagingRecord>(`/staging/${jobId}/records/${recordId}`, {
    method: 'PATCH',
    body: JSON.stringify({ field_name, corrected_value, reason }),
  });

export const excludeRecord = (jobId: string, recordId: string, reason: string) =>
  apiFetch<StagingRecord>(`/staging/${jobId}/records/${recordId}/exclude`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });

export const restoreRecord = (jobId: string, recordId: string, reason: string) =>
  apiFetch<StagingRecord>(`/staging/${jobId}/records/${recordId}/restore`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });

export interface ApprovalResult {
  job_id: string;
  status: string;
  committed_entities_count: number;
  created: number;
  updated: number;
  unchanged: number;
  retired: number;
  warning_records: number;
  already_committed: boolean;
  indexing_scheduled: boolean;
  message: string;
}

export const approveJob = (jobId: string, confirmDeletions = false) =>
  apiFetch<ApprovalResult>(
    `/staging/${jobId}/approve${confirmDeletions ? '?confirm_deletions=true' : ''}`,
    { method: 'POST' },
  );

/* ---------- Rollback ---------- */

export interface RollbackResult {
  job_id: string;
  status: string;
  removed: number;
  restored: number;
  message: string;
}

export const rollbackJob = (jobId: string) =>
  apiFetch<RollbackResult>(`/staging/${jobId}/rollback`, { method: 'POST' });

/* ---------- Data Explorer ---------- */

export interface EntityItem {
  id: string;
  schema_id: string;
  schema_name: string;
  external_key: string | null;
  version: number;
  is_current: boolean;
  attributes: Record<string, unknown>;
  provenance: Record<string, unknown>;
}

export const listEntities = (params: {
  schema_id?: string;
  q?: string;
  current_only?: boolean;
  limit: number;
  offset: number;
}) => {
  const qs = new URLSearchParams();
  if (params.schema_id) qs.set('schema_id', params.schema_id);
  if (params.q) qs.set('q', params.q);
  qs.set('current_only', String(params.current_only ?? true));
  qs.set('limit', String(params.limit));
  qs.set('offset', String(params.offset));
  return apiFetch<{ total: number; items: EntityItem[] }>(`/entities?${qs.toString()}`);
};

/** Download the CSV through fetch so the Authorization header is sent. */
export async function downloadEntitiesCsv(schema_id: string, q?: string): Promise<void> {
  const token = getToken();
  const qs = new URLSearchParams({ schema_id });
  if (q) qs.set('q', q);
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/api/v1/entities/export.csv?${qs.toString()}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
  } catch {
    throw new ApiError(0, 'Cannot reach the API server.');
  }
  if (!res.ok) throw new ApiError(res.status, `Export failed (${res.status}).`);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement('a');
  a.href = url;
  a.download = 'entities.csv';
  a.click();
  URL.revokeObjectURL(url);
}

/* ---------- Settings ---------- */

export interface SystemStatus {
  app_env: string;
  storage_backend: string;
  task_executor: string;
  embedding_provider: string;
  embedding_model: string;
  embedding_dimension: number;
  llm_provider: string;
  llm_model: string;
  llm_reachable: boolean | null;
  supported_webhook_events: string[];
}

export const getSystemStatus = () => apiFetch<SystemStatus>('/settings/system');

export interface Webhook {
  id: string;
  url: string;
  events: string[];
  is_active: boolean;
  secret?: string | null;
}

export interface WebhookDelivery {
  event_id: string;
  event_name: string;
  status: string;
  attempts: number;
  last_error: string | null;
  subscription_id: string;
}

export const listWebhooks = () => apiFetch<Webhook[]>('/settings/webhooks');
export const createWebhook = (url: string, events: string[]) =>
  apiFetch<Webhook>('/settings/webhooks', { method: 'POST', body: JSON.stringify({ url, events }) });
export const deleteWebhook = (id: string) =>
  apiFetch<{ status: string }>(`/settings/webhooks/${id}`, { method: 'DELETE' });
export const listDeliveries = () => apiFetch<WebhookDelivery[]>('/settings/webhooks/deliveries');


/* ---------- Documents (PDF / DOCX) ---------- */

export interface KnowledgeFile {
  id: string;
  file_name: string;
  file_size_bytes: number;
  chunks: number;
  published_chunks: number;
}

export const listKnowledgeFiles = () => apiFetch<KnowledgeFile[]>('/knowledge/files');

/** Questions built from this company's own documents, schemas and records. */
export const getSuggestions = (lang: 'ar' | 'en' = 'ar') =>
  apiFetch<string[]>(`/knowledge/suggestions?lang=${lang}`);
export const indexFile = (id: string) =>
  apiFetch<{ chunks: number }>(`/knowledge/files/${id}/index`, { method: 'POST' });
export const publishFile = (id: string) =>
  apiFetch<{ chunks: number }>(`/knowledge/files/${id}/publish`, { method: 'POST' });
export const unpublishFile = (id: string) =>
  apiFetch<{ chunks: number }>(`/knowledge/files/${id}/unpublish`, { method: 'POST' });
export const deleteKnowledgeFile = (id: string) =>
  apiFetch<{ status: string }>(`/knowledge/files/${id}`, { method: 'DELETE' });

/** Upload a document: create a holding job, verify + store the file, then parse and embed it. */
export async function uploadDocument(file: File): Promise<KnowledgeFile> {
  const job = await createJob(`Document: ${file.name}`, 'DELTA');
  const stored = await uploadFile(job.id, file);
  try {
    await indexFile(stored.id);
  } catch (err) {
    // keep the stored file: the Knowledge page offers "index failed - retry" for it
    throw err instanceof ApiError
      ? new ApiError(err.status, `Stored ${file.name} but indexing failed: ${err.message}. Retry it from the Knowledge page.`)
      : err;
  }
  const all = await listKnowledgeFiles();
  const found = all.find((f) => f.id === stored.id);
  if (!found) throw new ApiError(0, 'Document was stored but is not listed.');
  return found;
}
