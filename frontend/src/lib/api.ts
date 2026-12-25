import {
  AtlasApiError,
  type ErrorContext,
  sanitizeErrorMessage,
  sanitizeStreamErrorPayload,
} from './errorSanitizer.ts';

export type User = {
  id: number;
  name: string;
  email: string;
  role?: string;
  is_admin?: boolean;
  is_platform_admin?: boolean;
  is_org_admin?: boolean;
};

export type AdminEmployeeSearchItem = {
  user_id: number;
  employee_id: string;
  name: string;
  email: string;
  logged_in_status: 'Active' | 'Offline' | string;
  department: string;
};

export type AdminEmployeeSearchResponse = {
  items: AdminEmployeeSearchItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};

export type AdminEmployeeProfile = {
  user_id: number;
  employee_id: string;
  full_name: string;
  email: string;
  department: string;
  account_status: 'Active' | 'Revoked' | string;
};

export type AdminResourcePermissionScope = {
  allowed_units: string[];
  restricted_columns: string[];
  operations: string[];
  summary: string;
};

export type AdminEmployeeResource = {
  resource_id: string;
  resource_kind: 'database' | 'file';
  name: string;
  filename?: string;
  resource_type: string;
  dialect?: string;
  file_type?: string;
  access_status: 'Granted' | 'Revoked';
  usage_status: 'Used' | 'Not recently used' | 'Never used' | string;
  last_successful_access: string | null;
  permission_scope: AdminResourcePermissionScope;
  units_label: string;
  available_units: string[];
  available_columns: string[];
  columns_by_unit: Record<string, string[]>;
  supported_operations: string[];
};

export type AdminEmployeeResourcesResponse = {
  items: AdminEmployeeResource[];
  total: number;
  total_all: number;
};

export type AdminUsageActivityItem = {
  id: number;
  resource_id: string;
  resource_kind: 'database' | 'file' | string;
  resource_name: string;
  resource_type: string;
  activity_type: string;
  detail: string;
  table_or_sheet: string;
  execution_status: string;
  timestamp: string;
};

export type AdminUsageActivityResponse = {
  items: AdminUsageActivityItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};

export type AdminAuditLogItem = {
  id: number;
  action: string;
  resource: string;
  resource_id: string;
  administrator: string;
  timestamp: string;
  reason: string;
};

export type AdminAuditLogResponse = {
  items: AdminAuditLogItem[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
};
export type Chat = { id: number; title: string; created_at: string; updated_at: string };
export type DashboardLayoutItem = { x: number; y: number; w: number; h: number };
export type DashboardFilter = {
  id: string;
  label: string;
  table: string;
  column: string;
  filter_type: 'date_range' | 'category';
  options?: string[];
  value?: string | string[] | { from?: string; to?: string } | null;
};
export type DashboardWidget = {
  id: string;
  widget_type: 'kpi' | 'chart' | 'table';
  title: string;
  description?: string;
  question: string;
  source_id?: string | null;
  source_kind?: string | null;
  sql?: string | null;
  executable_sql?: string | null;
  dialect?: string | null;
  visualization?: {
    recommended: boolean;
    chart_type?: import('./chartContract').ChartType;
    title?: string;
    description?: string;
    x_axis?: string | null;
    y_axis?: string | null;
    category_field?: string | null;
    value_field?: string | null;
    series?: string[];
    stacked?: boolean;
    reason?: string;
  };
  config?: Record<string, unknown>;
  layout: DashboardLayoutItem;
  drilldown?: { enabled: boolean; dimension?: string | null };
  result_id?: string | null;
  rows: Array<Record<string, string | number | boolean | null>>;
  display_rows?: Array<Record<string, string | number | boolean | null>> | null;
  columns: string[];
  row_count: number;
  total_row_count?: number;
  pagination?: { page: number; page_size: number; total_rows: number; total_pages: number; has_next: boolean; stable_ordering: boolean; snapshot: string } | null;
  column_semantics?: Record<string, { type: import('../utils/format_number').SemanticType; confidence?: 'explicit' | 'schema' | 'alias' | 'fallback'; currency?: string }>;
  currency_conversion?: { target_currency: string; conversions: Record<string, { source_currency: string; target_currency: string; rate: string; timestamp: string | null; provider: string }> } | null;
  limitations?: string[];
  status: 'ready' | 'empty' | 'error' | 'stale' | 'unavailable' | 'pending' | string;
  error?: string | null;
  snapshot_expired?: boolean;
  affected_filter_ids?: string[];
  layer?: 'overview' | 'analysis' | 'details' | null;
  priority?: number | null;
  updated_at?: string | null;
};
export type DashboardQuality = {
  overall_status: 'verified' | 'needs_review' | 'unverified';
  data_verified: boolean;
  data_integrity_score: number;
  design_quality_score: number;
  dimensions_evaluated: string[];
  issue_counts: Record<'critical' | 'high' | 'medium' | 'low', number>;
  issues: Array<{
    dimension: string;
    severity: string;
    category: string;
    message: string;
    widget_id?: string | null;
    auto_corrected?: boolean;
  }>;
  auto_corrections: string[];
};
export type DashboardData = {
  dashboard_id: string;
  title: string;
  description?: string;
  purpose?: string;
  quality?: DashboardQuality;
  version: number;
  active_version: number;
  role: 'owner' | 'editor' | 'viewer' | string;
  chat_id?: number | null;
  source_ids: string[];
  filters: DashboardFilter[];
  layout?: Array<{ id: string } & DashboardLayoutItem>;
  widgets: DashboardWidget[];
  refresh_history?: Array<{ status: string; widgets_succeeded: number; widgets_failed: number; duration_ms: number; created_at: string }>;
  display_currency?: string;
  currency_rate_date?: string | null;
  currency_conversion?: {
    source_currency?: string | null;
    target_currency?: string | null;
    rate?: string | null;
    timestamp?: string | null;
    effective_date?: string | null;
    provider?: string | null;
    limitations?: string[];
  } | null;
  request_version?: number;
  stale?: boolean;
  refresh_meta?: {
    refreshed_widget_ids: string[];
    unchanged_widget_ids: string[];
    cache_hits: number;
    cache_misses: number;
    duration_ms: number;
    widget_timings_ms?: Record<string, number>;
  };
  created_at?: string;
  updated_at?: string;
};
export type DashboardDrilldownResult = {
  widget_id: string;
  dimension_column: string;
  dimension_value: unknown;
  status: string;
  error?: string | null;
  rows: Array<Record<string, string | number | boolean | null>>;
  columns: string[];
  row_count: number;
  total_row_count?: number;
  result_id?: string | null;
  column_semantics?: DashboardWidget['column_semantics'];
};

export type DashboardInsight = {
  id: string;
  kind: string;
  title: string;
  summary: string;
  metric: string;
  observed_value: number;
  comparison_value?: number | null;
  abs_change?: number | null;
  pct_change?: number | null;
  unit_type?: string;
  currency?: string | null;
  period?: string | null;
  widget_id: string;
  widget_title: string;
  evidence: Array<{ label: string; value: unknown }>;
  confidence: string;
  completeness: string;
  sampled_rows?: number;
  total_rows?: number;
};

export type DashboardAnomaly = {
  id: string;
  widget_id: string;
  widget_title: string;
  metric: string;
  dimension: string;
  dimension_label: string;
  observed_value: number;
  expected_value: number;
  deviation_abs: number;
  deviation_pct?: number | null;
  z_score: number;
  method: string;
  period?: string | null;
  severity: 'high' | 'medium' | 'low';
  sample_size: number;
  summary: string;
  evidence: Array<{ label: string; value: unknown }>;
};

export type CrossWidgetFinding = {
  id: string;
  kind: string;
  widget_ids: string[];
  widget_titles: string[];
  metrics: string[];
  summary: string;
  caveat: string;
  evidence: Array<{ label: string; value: unknown }>;
};

export type DashboardRecommendation = {
  id: string;
  kind: string;
  priority: 'high' | 'medium' | 'low';
  title: string;
  observation: string;
  recommendation: string;
  limitations: string;
  widget_id?: string | null;
  suggested_question?: string | null;
  evidence: Array<{ label: string; value: unknown }>;
};

export type DashboardIntelligence = {
  dashboard_id: string;
  dashboard_version: number;
  algorithm_version: string;
  cache_key: string;
  status: string;
  stale: boolean;
  from_cache: boolean;
  refreshing: boolean;
  generated_at: string;
  summary: string;
  summary_source: string;
  insights: DashboardInsight[];
  anomalies: DashboardAnomaly[];
  cross_widget: CrossWidgetFinding[];
  skipped_comparisons: Array<{ widget_ids: string[]; widget_titles: string[]; reason: string }>;
  recommendations: DashboardRecommendation[];
  timings: Record<string, number>;
};

export type DashboardAskResponse = {
  dashboard_id: string;
  widget_id?: string | null;
  question: string;
  answer: string;
  description: string;
  sql?: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  visualization?: { recommended?: boolean; chart_type?: string };
  limitations: string[];
  follow_up_suggestions: string[];
  error?: unknown;
};

export type ResultData = {
  rows: Array<Record<string, string | number | boolean | null>>; row_count: number; truncated: boolean; metadata?: boolean;
  answer?: string | null; description?: string | null;
  dashboard?: DashboardData | null;
  result_id?: string; total_row_count?: number; sql?: string | null; executable_sql?: string | null;
  sql_parameters?: Array<string | number | boolean | null>; dialect?: string | null; source_id?: string | null; source_label?: string | null; source_kind?: 'sql' | 'spreadsheet' | string | null;
  sql_is_parameterized?: boolean; sql_standalone_executable?: boolean; sql_conversion_note?: string | null;
  columns?: string[];
  column_semantics?: Record<string, { type: import('../utils/format_number').SemanticType; confidence?: 'explicit' | 'schema' | 'alias' | 'fallback'; currency?: string }>;
  currency_conversion?: { target_currency: string; conversions: Record<string, { source_currency: string; target_currency: string; rate: string; timestamp: string | null; provider: string }> } | null;
  display_rows?: Array<Record<string, string | number | boolean | null>>;
  follow_up_suggestions?: string[];
  pagination?: { page: number; page_size: number; total_rows: number; total_pages: number; has_next: boolean; stable_ordering: boolean; snapshot: string };
  clarification?: { id: string; questions: string[] } | null;
  verification?: { status: string; scope?: string; diagnostics?: Array<{ constraint: string; reason: string; clause_text?: string | null }> } | null;
  assumptions?: string[]; limitations?: string[];
  visualization?: { recommended: boolean; chart_type?: import('./chartContract').ChartType; title?: string; description?: string; x_axis?: string | null; y_axis?: string | null; category_field?: string | null; value_field?: string | null; series?: string[]; stacked?: boolean; reason?: string };
  provenance?: Array<{ kind: string; source_id: string; table: string }>;
  performance?: { request_id?: string; model_calls?: number; total_seconds?: number; total_ms?: number; response_time_ms?: number; cache_hits?: number; tot_branches?: number; execution_seconds?: number; sql_generation_strategy?: string; stages?: Record<string, number> } | null;
} | null;
export type Message = { id: number | string; clientKey?: string; role: 'user' | 'assistant'; content: string; result?: ResultData; created_at?: string };
export type Source = {
  id: string;
  label: string;
  kind: string;
  category?: 'sql' | 'file';
  filename?: string;
  sheets?: string[];
};
export type ModelSelection = { provider: 'amd' | 'gemini'; model: string };
export type Overview = {
  connected_databases: number; table_count: number; loaded_sheets: number; saved_chats: number;
  provider: ModelSelection['provider']; model: string; models: { sql: ModelSelection; schema: string }; available_models: Record<ModelSelection['provider'], string>; provider_status: Record<ModelSelection['provider'], boolean>; schema_status: Record<string, string>; sources: Source[];
};
export type DatabaseType = { id: string; label: string; default_port: number | null; requires_host: boolean; requires_credentials: boolean; driver_package: string };
export type DatabaseKnowledgeSummary = {
  has_active_knowledge: boolean;
  knowledge_version: number;
  source_count: number;
  document_count: number;
  conflict_count: number;
  stale: boolean;
  stale_reason: string;
  updated_at: string;
  counts?: {
    tables: number;
    columns: number;
    relationships: number;
    business_terms: number;
    calculations: number;
    business_rules: number;
  };
};

export type Database = {
  dialect: string;
  id: string;
  label: string;
  host: string;
  port: number;
  username: string;
  database: string;
  schema_name?: string;
  auth_mode?: 'sql' | 'windows';
  target_fingerprint?: string;
  connected: boolean;
  access_revoked?: boolean;
  configured?: boolean;
  supported?: boolean;
  knowledge?: DatabaseKnowledgeSummary;
};

export type KnowledgeDocument = {
  id: string;
  datasource_id: string;
  original_filename: string;
  file_ext: string;
  file_format?: string;
  file_size: number;
  file_hash: string;
  version_number: number;
  last_valid_version: number;
  status: string;
  match_status: string;
  match_score: number;
  match_report: {
    match_status?: string;
    score?: number;
    reason?: string;
    signals?: {
      database_name_matched?: boolean;
      schema_name_matched?: boolean;
      matched_table_count?: number;
      total_live_tables?: number;
      matched_qualified_columns?: number;
      matched_standalone_columns?: number;
    };
    coverage?: {
      matched_tables?: string[];
      total_live_tables?: number;
      table_coverage_pct?: number;
      matched_columns?: string[];
      unmatched_documented_tables?: string[];
      unmatched_documented_columns?: string[];
    };
    injection_warnings?: string[];
  };
  source_removed: boolean;
  source_removed_at: string;
  source_status?: 'stored' | 'removed';
  knowledge_deleted: boolean;
  knowledge_status?: 'active' | 'pending_confirmation' | 'stale' | 'deleted' | 'none';
  learned_knowledge_active?: boolean;
  awaiting_confirmation?: boolean;
  knowledge_version?: number;
  active_version_summary?: Record<string, unknown> | null;
  error_message: string;
  last_processed_at: string;
  created_at: string;
  updated_at: string;
};

export type RejectionRecord = {
  id: number;
  filename: string;
  match_status: string;
  outcome: string;
  reason: string;
  created_at: string;
};

export type VerifiedRelationship = {
  from_table: string;
  from_column: string;
  to_table: string;
  to_column: string;
  description?: string;
  verification_status: 'Verified' | 'Needs review' | 'Conflict' | 'Unverified' | string;
  physical_fk?: boolean;
  cardinality?: string;
  fanout_risk?: string;
  evidence?: string[];
  has_conflict?: boolean;
  provenance?: Array<{ document_id?: string; filename?: string; version?: number }>;
};

export type KnowledgeConflict = {
  kind: string;
  key: string;
  existing: { definition: string; provenance?: { filename?: string; version?: number } };
  conflicting: { definition: string; provenance?: { filename?: string; version?: number } };
};

export type KnowledgeOverview = {
  datasource_id: string;
  label: string;
  database: string;
  summary: DatabaseKnowledgeSummary;
  documents: KnowledgeDocument[];
  recent_rejections?: RejectionRecord[];
  active_knowledge: Record<string, unknown> | null;
  conflicts: KnowledgeConflict[];
  supported_formats: Array<{ ext: string; label: string; supported: boolean; note?: string | null }>;
  max_file_bytes: number;
};

export type KnowledgeDocumentDetail = {
  datasource_id: string;
  datasource_label: string;
  database_name: string;
  knowledge_version: number;
  document: KnowledgeDocument;
  extracted: Record<string, unknown>;
  relationships: VerifiedRelationship[];
  summary: Record<string, unknown>;
  conflicts?: KnowledgeConflict[];
  versions: Array<{
    version_number: number;
    file_hash: string;
    match_status: string;
    status: string;
    is_active: boolean;
    summary: Record<string, unknown>;
    created_at: string;
  }>;
};
export type SavedFile = { filename: string; size: number; supported?: boolean; access_revoked?: boolean };
export type FilesInfo = { files: SavedFile[]; sheets: string[] };
export type Column = { type: string; nullable?: boolean; primary_key?: boolean; hint?: string };
export type SchemaRelationship = {
  from_table: string;
  from_columns: string[];
  to_table: string;
  to_columns: string[];
  verification_status?: 'verified' | 'inferred' | 'unverified' | string;
  cardinality?: string;
};
export type DbSchema = {
  label?: string;
  dialect?: string;
  tables: Record<string, { description?: string; columns: Record<string, Column>; unique_constraints?: string[][] }>;
  relationships: SchemaRelationship[];
};
export type SchemaResponse = {
  source_id?: string;
  source_label?: string;
  source_kind?: string;
  schema: {
    sql: Record<string, DbSchema>;
    excel: Record<string, { description?: string; columns: Record<string, Column>; source_file?: string; sheet?: string }>;
  };
  status: Record<string, string>;
  errors?: Record<string, string>;
};
export type SchemaWorkspaceLayout = {
  scope_key: string;
  layout_version?: number;
  positions: Record<string, { x: number; y: number }>;
  viewport?: { x: number; y: number; zoom: number } | null;
  left_open?: boolean;
  right_open?: boolean;
  view_mode?: 'relationships' | 'focus' | 'overview';
  hidden_ids?: string[];
  collapsed_ids?: string[];
  updated_at?: string;
};
export type EmailAccount = { id: number; email: string; smtp_host: string; smtp_port: number; is_default: boolean };

function inferErrorContext(url: string): ErrorContext {
  if (url.startsWith('/auth/')) return 'auth';
  if (url.startsWith('/databases') && url.includes('/knowledge/documents')) return 'upload';
  if (url.startsWith('/databases')) return 'database_connection';
  if (url.startsWith('/files')) return 'upload';
  if (url.startsWith('/schema')) return 'schema';
  if (url.startsWith('/email')) return 'email';
  if (url.startsWith('/dashboards')) return 'dashboard';
  if (url.startsWith('/results')) return 'database';
  if (url.startsWith('/model')) return 'ai_provider';
  return 'default';
}

export async function request<T>(url: string, options: RequestInit = {}): Promise<T> {
  const context = inferErrorContext(url);
  let response: Response;
  try {
    response = await fetch(`/api${url}`, {
      credentials: 'include',
      headers: options.body instanceof FormData ? undefined : { 'Content-Type': 'application/json' },
      ...options,
    });
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') throw err;
    throw new AtlasApiError(sanitizeErrorMessage(err, 'network'), { code: 'NETWORK_ERROR' });
  }
  if (!response.ok) {
    let rawMessage: unknown = '';
    let code: string | undefined;
    let correlationId: string | undefined = response.headers.get('X-Correlation-ID') ?? undefined;
    try {
      const content = await response.json();
      rawMessage = content?.error?.message ?? content?.detail ?? content?.message ?? '';
      if (typeof content?.error?.code === 'string') code = content.error.code;
      if (typeof content?.error?.correlation_id === 'string') {
        correlationId = content.error.correlation_id;
      }
    } catch {
      /* plain-text or HTML error body — never expose raw body */
    }
    const safeMessage = sanitizeErrorMessage(rawMessage, context, {
      status: response.status,
      code,
    });
    throw new AtlasApiError(safeMessage, {
      status: response.status,
      code,
      correlationId,
    });
  }
  return (await response.json()) as T;
}

export const api = {
  me: () => request<{ user: User }>('/auth/me'),
  login: (email: string, password: string) => request<{ user: User }>('/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) }),
  signup: (name: string, email: string, password: string) => request<{ user: User }>('/auth/signup', { method: 'POST', body: JSON.stringify({ name, email, password }) }),
  logout: () => request('/auth/logout', { method: 'POST' }),
  overview: () => request<Overview>('/overview'),
  model: () => request<ModelSelection>('/model'),
  setModel: (selection: ModelSelection) => request<ModelSelection>('/model', { method: 'PUT', body: JSON.stringify(selection) }),
  modelHealth: (provider: ModelSelection['provider']) => request<{ provider: string; configured: boolean; reachable: boolean | null; model_available?: boolean | null; models?: string[]; error?: string }>(`/model/health?provider=${encodeURIComponent(provider)}`),
  chats: () => request<Chat[]>('/chats'),
  chat: (id: number) => request<{ id: number; messages: Message[]; active_source_id?: string | null }>(`/chats/${id}`),
  deleteChat: (id: number) => request(`/chats/${id}`, { method: 'DELETE' }),
  renameChat: (id: number, title: string) => request(`/chats/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) }),
  databases: () => request<Database[]>('/databases'),
  databaseTypes: () => request<DatabaseType[]>('/database-types'),
  addDatabase: (payload: { dialect: string; label: string; host: string; port: number; username: string; password: string; database: string; schema_name?: string }) => request<{ id: string; connected: boolean; warning?: string }>('/databases', { method: 'POST', body: JSON.stringify(payload) }),
  updateDatabase: (
    id: string,
    payload: {
      dialect: string;
      label: string;
      host: string;
      port: number;
      username: string;
      password?: string;
      database: string;
      schema_name?: string;
      auth_mode?: 'sql' | 'windows';
      save_disconnected?: boolean;
    },
  ) =>
    request<Database & { target_changed?: boolean; warning?: string | null }>(
      `/databases/${encodeURIComponent(id)}`,
      { method: 'PUT', body: JSON.stringify(payload) },
    ),
  testDatabase: (
    id: string | null,
    payload: {
      dialect: string;
      label: string;
      host: string;
      port: number;
      username: string;
      password?: string;
      database: string;
      schema_name?: string;
      auth_mode?: 'sql' | 'windows';
    },
  ) =>
    request<{ ok: boolean; message: string }>(
      id ? `/databases/${encodeURIComponent(id)}/test` : '/databases/test',
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  databaseKnowledge: (id: string) =>
    request<KnowledgeOverview>(`/databases/${encodeURIComponent(id)}/knowledge`),
  uploadKnowledgeDocument: (id: string, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return request<{
      document: KnowledgeDocument | null;
      rejected?: boolean;
      awaiting_confirmation?: boolean;
      match_status?: string;
      unchanged?: boolean;
      error?: string;
      conflicts?: KnowledgeConflict[];
      active_knowledge?: DatabaseKnowledgeSummary;
    }>(`/databases/${encodeURIComponent(id)}/knowledge/documents`, { method: 'POST', body: form });
  },
  replaceKnowledgeDocument: (id: string, documentId: string, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return request<{
      document: KnowledgeDocument | null;
      rejected?: boolean;
      awaiting_confirmation?: boolean;
      match_status?: string;
      unchanged?: boolean;
      previous_version_preserved?: boolean;
      error?: string;
      conflicts?: KnowledgeConflict[];
      active_knowledge?: DatabaseKnowledgeSummary;
    }>(`/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}/replace`, {
      method: 'POST',
      body: form,
    });
  },
  confirmPartialDocument: (id: string, documentId: string) =>
    request<{ ok: boolean; document: KnowledgeDocument; active_knowledge: DatabaseKnowledgeSummary; conflicts: KnowledgeConflict[] }>(
      `/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}/confirm`,
      { method: 'POST' },
    ),
  discardPartialDocument: (id: string, documentId: string) =>
    request<{ ok: boolean; active_knowledge: DatabaseKnowledgeSummary }>(
      `/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}/discard`,
      { method: 'POST' },
    ),
  knowledgeDocumentDetail: (id: string, documentId: string) =>
    request<KnowledgeDocumentDetail>(
      `/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}`,
    ),
  removeKnowledgeSource: (id: string, documentId: string) =>
    request<{ ok: boolean; learned_knowledge_preserved: boolean; message?: string; active_knowledge: DatabaseKnowledgeSummary }>(
      `/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}`,
      { method: 'DELETE' },
    ),
  deleteLearnedKnowledge: (id: string, documentId: string) =>
    request<{ ok: boolean; remaining_sources: number; active_knowledge: DatabaseKnowledgeSummary }>(
      `/databases/${encodeURIComponent(id)}/knowledge/documents/${encodeURIComponent(documentId)}/learned`,
      { method: 'DELETE' },
    ),
  connectDb: (id: string) => request(`/databases/${encodeURIComponent(id)}/connect`, { method: 'POST' }),
  disconnectDb: (id: string) => request(`/databases/${encodeURIComponent(id)}/disconnect`, { method: 'POST' }),
  deleteDb: (id: string) => request(`/databases/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  files: () => request<FilesInfo>('/files'),
  upload: (file: File) => { const form = new FormData(); form.append('file', file); return request<{ filename: string; sheets: string[] }>('/files', { method: 'POST', body: form }); },
  deleteFile: (name: string) => request(`/files/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  stopGeneration: (requestId: string) => request<{ ok: boolean; stopped: boolean }>(
    '/chat/stop', { method: 'POST', body: JSON.stringify({ request_id: requestId }) }
  ),
  chatStatus: (params?: { requestId?: string; chatId?: number }) => {
    const qs = new URLSearchParams();
    if (params?.requestId) qs.set('request_id', params.requestId);
    if (params?.chatId !== undefined) qs.set('chat_id', String(params.chatId));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<{
      job?: { request_id: string; chat_id: number | null; status: string; progress?: string | null; message_id?: number | null } | null;
      active?: Array<{ request_id: string; chat_id: number | null; status: string; progress?: string | null }>;
    }>(`/chat/status${suffix}`);
  },
  resultPage: (id: string, page: number, pageSize: number) => request<NonNullable<ResultData>>(`/results/${encodeURIComponent(id)}?page=${page}&page_size=${pageSize}`),
  schema: (refresh = false, sourceId?: string | null) => {
    const qs = new URLSearchParams();
    if (refresh) qs.set('refresh', 'true');
    if (sourceId && sourceId !== 'all') qs.set('source_id', sourceId);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<SchemaResponse>(`/schema${suffix}`);
  },
  schemaLayout: (scopeKey: string) => request<SchemaWorkspaceLayout>(`/schema/layout?scope_key=${encodeURIComponent(scopeKey)}`),
  saveSchemaLayout: (payload: SchemaWorkspaceLayout) => request<SchemaWorkspaceLayout>('/schema/layout', { method: 'PUT', body: JSON.stringify(payload) }),
  schemaProgress: () =>
  request<{status: string;component: string;phase?: string;detail: string;}>('/schema/progress'),
  emailAccounts: () => request<EmailAccount[]>('/email/accounts'),
  addEmail: (payload: { email: string; password: string; smtp_host: string; smtp_port?: number }) => request('/email/accounts', { method: 'POST', body: JSON.stringify(payload) }),
  deleteEmail: (id: number) => request(`/email/accounts/${id}`, { method: 'DELETE' }),
  defaultEmail: (id: number) => request(`/email/accounts/${id}/default`, { method: 'POST' }),
  draft: (chatId: number, messageId: number) => request<{ subject: string; body: string }>(`/email/draft/${chatId}/${messageId}`),
  sendEmail: (payload: Record<string, unknown>) => request('/email/send', { method: 'POST', body: JSON.stringify(payload) }),
  dashboards: (chatId?: number) => request<Array<{ dashboard_id: string; title: string; version: number; chat_id?: number | null; updated_at: string }>>(chatId !== undefined ? `/dashboards?chat_id=${chatId}` : '/dashboards'),
  dashboard: (id: string, version?: number) => request<DashboardData>(`/dashboards/${encodeURIComponent(id)}${version ? `?version=${version}` : ''}`),
  patchDashboard: (id: string, payload: { title?: string; description?: string; filters?: DashboardFilter[]; layout?: Array<{ id: string } & DashboardLayoutItem>; widgets?: Array<Partial<DashboardWidget> & { id: string }>; display_currency?: string; rate_date?: string | null; change_summary?: string }) =>
    request<DashboardData>(`/dashboards/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  refreshDashboard: (
    id: string,
    payload: { widget_id?: string; filters?: DashboardFilter[]; changed_filter_ids?: string[]; bypass_cache?: boolean; request_version?: number } = {},
    signal?: AbortSignal,
  ) =>
    request<DashboardData>(`/dashboards/${encodeURIComponent(id)}/refresh`, { method: 'POST', body: JSON.stringify(payload), signal }),
  addDashboardWidget: (id: string, payload: { question: string; widget_type?: 'kpi' | 'chart' | 'table'; preferred_chart_type?: string }) =>
    request<DashboardData>(`/dashboards/${encodeURIComponent(id)}/widgets`, { method: 'POST', body: JSON.stringify(payload) }),
  drilldownWidget: (dashboardId: string, widgetId: string, payload: { dimension_column: string; dimension_value: unknown }) =>
    request<DashboardDrilldownResult>(`/dashboards/${encodeURIComponent(dashboardId)}/widgets/${encodeURIComponent(widgetId)}/drilldown`, { method: 'POST', body: JSON.stringify(payload) }),
  dashboardVersions: (id: string) => request<{ dashboard_id: string; versions: Array<{ version_number: number; change_summary: string; created_at: string }> }>(`/dashboards/${encodeURIComponent(id)}/versions`),
  restoreDashboardVersion: (id: string, version: number) => request<DashboardData>(`/dashboards/${encodeURIComponent(id)}/restore/${version}`, { method: 'POST' }),
  deleteDashboard: (id: string) => request(`/dashboards/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  dashboardIntelligence: (id: string, useQwen = false, signal?: AbortSignal) =>
    request<DashboardIntelligence>(
      `/dashboards/${encodeURIComponent(id)}/intelligence${useQwen ? '?use_qwen=true' : ''}`,
      { signal },
    ),
  refreshDashboardIntelligence: (
    id: string,
    payload: { filters?: DashboardFilter[]; use_qwen?: boolean } = {},
    signal?: AbortSignal,
  ) =>
    request<DashboardIntelligence>(`/dashboards/${encodeURIComponent(id)}/intelligence/refresh`, {
      method: 'POST',
      body: JSON.stringify(payload),
      signal,
    }),
  dismissDashboardRecommendation: (id: string, recommendationId: string) =>
    request<{ ok: boolean; recommendation_id: string }>(`/dashboards/${encodeURIComponent(id)}/intelligence/dismiss`, {
      method: 'POST',
      body: JSON.stringify({ recommendation_id: recommendationId }),
    }),
  askDashboard: (
    id: string,
    payload: { question: string; widget_id?: string; filters?: DashboardFilter[]; conversation?: Array<{ role: string; content: string; result?: unknown }> },
  ) =>
    request<DashboardAskResponse>(`/dashboards/${encodeURIComponent(id)}/ask`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  emailDashboard: (
    id: string,
    payload: {
      sender_id: number;
      recipients: string;
      subject: string;
      body?: string;
      converted?: boolean;
      currency?: string;
      filters?: DashboardFilter[];
    },
  ) =>
    request<{ ok: boolean; recipients: string[]; filename: string }>(
      `/dashboards/${encodeURIComponent(id)}/email`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  adminSearchEmployees: (params: { q?: string; page?: number; page_size?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.q) qs.set('q', params.q);
    if (params.page) qs.set('page', String(params.page));
    if (params.page_size) qs.set('page_size', String(params.page_size));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<AdminEmployeeSearchResponse>(`/admin/employees${suffix}`);
  },
  adminGetEmployee: (userId: number) =>
    request<AdminEmployeeProfile>(`/admin/employees/${encodeURIComponent(String(userId))}`),
  adminGetEmployeeResources: (
    userId: number,
    params: { type?: string; access?: string; q?: string } = {},
  ) => {
    const qs = new URLSearchParams();
    if (params.type && params.type !== 'all') qs.set('type', params.type);
    if (params.access && params.access !== 'all') qs.set('access', params.access);
    if (params.q) qs.set('q', params.q);
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<AdminEmployeeResourcesResponse>(
      `/admin/employees/${encodeURIComponent(String(userId))}/resources${suffix}`,
    );
  },
  adminUpdateEmployeeResourcePermissions: (
    userId: number,
    resourceId: string,
    payload: {
      allowed_units: string[];
      restricted_columns: string[];
      operations: string[];
      reason: string;
    },
  ) =>
    request<{ ok: boolean; resource_id: string; access_status: string; permission_scope: AdminResourcePermissionScope }>(
      `/admin/employees/${encodeURIComponent(String(userId))}/resources/${encodeURIComponent(resourceId)}/permissions`,
      { method: 'PUT', body: JSON.stringify(payload) },
    ),
  adminRevokeEmployeeResourceAccess: (
    userId: number,
    resourceId: string,
    payload: { reason: string },
  ) =>
    request<{ ok: boolean; resource_id: string; access_status: string }>(
      `/admin/employees/${encodeURIComponent(String(userId))}/resources/${encodeURIComponent(resourceId)}/revoke`,
      { method: 'POST', body: JSON.stringify(payload) },
    ),
  adminGetEmployeeUsage: (
    userId: number,
    params: { resource_type?: string; activity_type?: string; page?: number; page_size?: number } = {},
  ) => {
    const qs = new URLSearchParams();
    if (params.resource_type && params.resource_type !== 'all') qs.set('resource_type', params.resource_type);
    if (params.activity_type && params.activity_type !== 'all') qs.set('activity_type', params.activity_type);
    if (params.page) qs.set('page', String(params.page));
    if (params.page_size) qs.set('page_size', String(params.page_size));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<AdminUsageActivityResponse>(
      `/admin/employees/${encodeURIComponent(String(userId))}/usage${suffix}`,
    );
  },
  adminGetEmployeeAudit: (
    userId: number,
    params: { page?: number; page_size?: number } = {},
  ) => {
    const qs = new URLSearchParams();
    if (params.page) qs.set('page', String(params.page));
    if (params.page_size) qs.set('page_size', String(params.page_size));
    const suffix = qs.toString() ? `?${qs.toString()}` : '';
    return request<AdminAuditLogResponse>(
      `/admin/employees/${encodeURIComponent(String(userId))}/audit${suffix}`,
    );
  },
};

export type TableStreamEventData =
  | {
      phase: 'columns';
      columns: string[];
      column_semantics?: NonNullable<ResultData>['column_semantics'];
      total_row_count?: number;
      dialect?: string | null;
      sql?: string;
    }
  | {
      phase: 'rows';
      offset: number;
      rows: Array<Record<string, string | number | boolean | null>>;
    }
  | {
      phase: 'done';
      row_count: number;
    };

export type StreamEvent =
  | { kind: 'progress'; data: { component: string; phase: string; detail: string } }
  | { kind: 'token'; data: { delta: string } }
  | { kind: 'text_done'; data: Record<string, never> }
  | { kind: 'table'; data: TableStreamEventData }
  | { kind: 'answer'; data: { chat_id: number; message_id: number; answer: string; result: ResultData } }
  | { kind: 'error'; data: { chat_id?: number; message: string; code?: string; stage?: string; correlation_id?: string; follow_up_suggestions?: string[]; remaining_budget?: number; result?: ResultData } }
  | { kind: 'cancelled'; data: Record<string, never> };

export async function streamQuestion(
  question: string,
  chatId: number | null,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  requestId?: string,
  resumeId?: string,
  _legacyAnalysisMode?: 'strict' | 'exploratory',
  sourceId?: string,
): Promise<void> {
  let response: Response;
  const cleanSourceId = sourceId && sourceId !== 'all' ? sourceId : undefined;
  try {
    response = await fetch('/api/chat/ask', {
      method: 'POST', credentials: 'include', signal,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        question,
        chat_id: chatId,
        request_id: requestId,
        resume_id: resumeId,
        ...(cleanSourceId ? { source_id: cleanSourceId } : {}),
      }),
    });
  } catch (err) {
    if (err instanceof Error && err.name === 'AbortError') throw err;
    throw new AtlasApiError(sanitizeErrorMessage(err, 'network'), { code: 'NETWORK_ERROR' });
  }
  if (!response.ok || !response.body) {
    let rawReason: unknown = '';
    let code: string | undefined;
    let correlationId: string | undefined = response.headers.get('X-Correlation-ID') ?? undefined;
    try {
      const data = await response.json();
      rawReason = data?.error?.message ?? data?.detail ?? data?.message ?? '';
      if (typeof data?.error?.code === 'string') code = data.error.code;
      if (typeof data?.error?.correlation_id === 'string') {
        correlationId = data.error.correlation_id;
      }
    } catch { /* ignored */ }
    const safeReason = sanitizeErrorMessage(rawReason, 'stream', {
      status: response.status,
      code,
    });
    throw new AtlasApiError(safeReason, { status: response.status, code, correlationId });
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = '';
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      pending += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
      let split = pending.indexOf('\n\n');
      while (split !== -1) {
        const block = pending.slice(0, split);
        pending = pending.slice(split + 2);
        const event = block.match(/^event:\s*(.+)$/m)?.[1];
        const json = block.match(/^data:\s*(.*)$/m)?.[1];
        if (json && ['progress', 'token', 'text_done', 'table', 'answer', 'error', 'cancelled'].includes(event || '')) {
          let parsed: Record<string, unknown>;
          try {
            parsed = JSON.parse(json) as Record<string, unknown>;
          } catch {
            onEvent({
              kind: 'error',
              data: {
                message: sanitizeErrorMessage('', 'stream'),
                code: 'STREAM_PARSE_ERROR',
              },
            });
            try { await reader.cancel(); } catch { /* ignored */ }
            return;
          }
          if (event === 'error') {
            const sanitized = sanitizeStreamErrorPayload({
              message: parsed.message,
              code: typeof parsed.code === 'string' ? parsed.code : undefined,
              correlation_id: typeof parsed.correlation_id === 'string' ? parsed.correlation_id : undefined,
              follow_up_suggestions:
                parsed.follow_up_suggestions ??
                (parsed.result && typeof parsed.result === 'object'
                  ? (parsed.result as Record<string, unknown>).follow_up_suggestions
                  : undefined),
            });
            onEvent({
              kind: 'error',
              data: {
                ...parsed,
                message: sanitized.message,
                code: sanitized.code,
                correlation_id: sanitized.correlationId,
                follow_up_suggestions: sanitized.followUpSuggestions,
              } as Extract<StreamEvent, { kind: 'error' }>['data'],
            });
          } else {
            onEvent({ kind: event as StreamEvent['kind'], data: parsed } as StreamEvent);
          }
          if (event !== 'progress' && event !== 'token' && event !== 'text_done' && event !== 'table') {
            // A terminal event settles analysis even if a proxy keeps SSE open.
            try { await reader.cancel(); } catch { /* terminal payload already delivered */ }
            return;
          }
        }
        split = pending.indexOf('\n\n');
      }
    }
  } finally { reader.releaseLock(); }
}
