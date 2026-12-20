/**
 * Centralized frontend error sanitization for Atlas AI.
 *
 * Defense-in-depth layer ensuring raw backend exceptions, LLM provider responses,
 * SQL queries, stack traces, filesystem paths, connection strings, API keys, or
 * internal infrastructure details are NEVER displayed to end users.
 */

export const DEFAULT_ERROR_MESSAGE =
  'Something went wrong while processing your request. Please try again.';

export type ErrorContext =
  | 'default'
  | 'unexpected'
  | 'chat'
  | 'ai_provider'
  | 'database'
  | 'database_connection'
  | 'schema'
  | 'upload'
  | 'auth'
  | 'dashboard'
  | 'email'
  | 'export'
  | 'stream'
  | 'network';

export const SAFE_ERROR_MESSAGES: Record<ErrorContext, string> = {
  default: DEFAULT_ERROR_MESSAGE,
  unexpected: 'Something went wrong. Please try again.',
  chat: DEFAULT_ERROR_MESSAGE,
  ai_provider: "Atlas AI couldn't complete your request. Please try again.",
  database: "We couldn't retrieve your data. Please try again.",
  database_connection:
    "We couldn't connect to the database. Please check your connection settings and try again.",
  schema: "We couldn't inspect the database schema. Please try again.",
  upload: "We couldn't process this file. Please check the file and try again.",
  auth: 'Your session has expired. Please sign in again.',
  dashboard: "We couldn't update the dashboard. Please try again.",
  email: "We couldn't send the email right now. Please check your email settings and try again.",
  export: "We couldn't export this data. Please try again.",
  stream: DEFAULT_ERROR_MESSAGE,
  network: "We couldn't reach the server. Please check your connection and try again.",
};

const CODE_TO_SAFE_MESSAGE: Record<string, string> = {
  INTERNAL_ERROR: DEFAULT_ERROR_MESSAGE,
  AI_PROVIDER_ERROR: SAFE_ERROR_MESSAGES.ai_provider,
  AI_PROVIDER_TIMEOUT: 'Atlas AI took too long to respond. Please try again.',
  AI_PROVIDER_RATE_LIMIT: 'Atlas AI is temporarily busy. Please wait a moment and try again.',
  DATABASE_ERROR: SAFE_ERROR_MESSAGES.database,
  DATABASE_CONNECTION_ERROR: SAFE_ERROR_MESSAGES.database_connection,
  SCHEMA_ERROR: SAFE_ERROR_MESSAGES.schema,
  FILE_UPLOAD_ERROR: SAFE_ERROR_MESSAGES.upload,
  AUTH_SESSION_EXPIRED: 'Your session has expired. Please sign in again.',
  AUTH_REQUIRED: 'Please sign in.',
  AUTH_INVALID_CREDENTIALS: 'Invalid email or password.',
  EMAIL_DELIVERY_ERROR: SAFE_ERROR_MESSAGES.email,
  ANALYSIS_TIMEOUT: 'The request took too long to complete. Please try again.',
  ANALYSIS_DEADLINE: 'The request took too long to complete. Please try again.',
  RATE_LIMITED: 'Too many requests. Please wait a moment and try again.',
  FORBIDDEN: 'You do not have permission to perform this action.',
  NOT_FOUND: 'The requested item could not be found.',
  STREAM_ERROR: DEFAULT_ERROR_MESSAGE,
};

const UNSAFE_PATTERNS: RegExp[] = [
  // Python / JS stack traces & frames
  /traceback\s*\(most recent call last\)/i,
  /File\s+"[^"]+\.py",\s+line\s+\d+/i,
  /\bat\s+[A-Za-z0-9_.$]+\s+\([^)]+:\d+:\d+\)/,
  // Python / DB / HTTP exception class names
  /\b(?:OperationalError|ProgrammingError|IntegrityError|InterfaceError|DataError|DatabaseError|DBAPIError|SQLAlchemyError|ModelGatewayError|HTTPError|URLError|UnboundLocalError|AttributeError|TypeError|RuntimeError|KeyError|IndexError|ZeroDivisionError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|JSONDecodeError|SMTPException|SMTPAuthenticationError|SMTPConnectError|ConnectionRefusedError|ConnectionResetError|BrokenPipeError|SSLError|TimeoutError|OSError|AssertionError|NotImplementedError|ValueError|SyntaxError|ReferenceError)\b/,
  // Internal driver / library names
  /\b(?:pyodbc|pymysql|psycopg2?|sqlite3|sqlalchemy|urllib3|httpx|aiohttp|uvicorn|starlette|fastapi|pydantic|openpyxl|sqlglot)\b/i,
  // Raw SQL statements
  /\b(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\S+\s+SET|DELETE\s+FROM|CREATE\s+TABLE|DROP\s+TABLE|ALTER\s+TABLE)\b/is,
  // Database connection strings / DSNs
  /(?:postgresql|postgres|mysql|mariadb|mssql|oracle|sqlite)(?:\+[a-z0-9_]+)?:/i,
  /\bDRIVER\s*=\s*\{|\bSERVER\s*=|\bPWD\s*=|\bUID\s*=/i,
  // API keys, tokens, auth headers, env vars
  /\b(?:sk-[A-Za-z0-9_-]{8,}|nvapi-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{12,})\b/,
  /\b(?:OPENAI_API_KEY|GEMINI_API_KEY|NVIDIA_API_KEY|AMD_API_KEY|WEB_SESSION_SECRET|ATLAS_ENCRYPTION_KEY|DATABASE_URL)\b/,
  /\b(?:authorization\s*:|bearer\s+[A-Za-z0-9._~+/=-]{8,}|x-api-key\s*:|invalid_api_key|incorrect api key)\b/i,
  // Internal URLs & service ports
  /https?:\/\/(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]|api\.openai\.com|integrate\.api\.nvidia\.com|generativelanguage\.googleapis\.com)/i,
  /:(?:11434|5432|1433|3306|6379)\b/,
  // Filesystem paths
  /(?:[A-Za-z]:\\(?:Users|Windows|Program Files|Projects|app|src|var|tmp)[^\s]*|\/(?:Users|home|var|etc|app|opt|usr|tmp)\/[^\s]+|site-packages)/i,
  // Raw JSON/HTML provider error dumps or internal log directives
  /"error"\s*:\s*\{/i,
  /\b(?:status_code\s*=|provider_code\s*=|RESOURCE_EXHAUSTED|MODEL_GATEWAY_FAILURE|check the backend error log)\b/i,
  /<html[\s>]|<!doctype\s+html/i,
  // Raw browser fetch failure strings
  /\b(?:failed to fetch|networkerror when attempting|load failed|unexpected token\s+['"<])\b/i,
  // Raw generic HTTP status text
  /^Request failed \(\d{3}\)$/i,
];

export class AtlasApiError extends Error {
  readonly status?: number;
  readonly code?: string;
  readonly correlationId?: string;

  constructor(
    message: string,
    options?: { status?: number; code?: string; correlationId?: string },
  ) {
    super(message);
    this.name = 'AtlasApiError';
    this.status = options?.status;
    this.code = options?.code;
    this.correlationId = options?.correlationId;
  }
}

export function isUnsafeErrorMessage(message: string): boolean {
  const trimmed = message.trim();
  if (!trimmed) return true;
  if (trimmed.length > 360 || trimmed.includes('\n')) return true;
  return UNSAFE_PATTERNS.some(pattern => pattern.test(trimmed));
}

export function fallbackForContext(context: ErrorContext = 'default'): string {
  return SAFE_ERROR_MESSAGES[context] ?? DEFAULT_ERROR_MESSAGE;
}

export function sanitizeErrorMessage(
  input: unknown,
  context: ErrorContext = 'default',
  options?: { status?: number; code?: string },
): string {
  const fallback = fallbackForContext(context);
  const status =
    options?.status ?? (input instanceof AtlasApiError ? input.status : undefined);
  const code =
    options?.code ?? (input instanceof AtlasApiError ? input.code : undefined);

  let raw = '';
  if (typeof input === 'string') {
    raw = input.trim();
  } else if (input instanceof Error) {
    raw = (input.message || '').trim();
  } else if (input && typeof input === 'object' && 'message' in input) {
    raw = String((input as { message?: unknown }).message ?? '').trim();
  }

  // Session expiration / unauthorized handling (preserve invalid login credentials on auth forms)
  if (status === 401) {
    if (
      context === 'auth' &&
      raw &&
      !isUnsafeErrorMessage(raw) &&
      /invalid|incorrect|password|email|credentials|account/i.test(raw)
    ) {
      return raw;
    }
    if (raw && /expired|signed out/i.test(raw) && !isUnsafeErrorMessage(raw)) {
      return 'Your session has expired. Please sign in again.';
    }
    return context === 'auth'
      ? 'Invalid email or password.'
      : 'Your session has expired. Please sign in again.';
  }

  if (status === 429) {
    if (raw && !isUnsafeErrorMessage(raw)) return raw;
    return CODE_TO_SAFE_MESSAGE.RATE_LIMITED;
  }

  // Known backend error codes with unsafe or missing raw messages
  if (code && CODE_TO_SAFE_MESSAGE[code]) {
    if (!raw || isUnsafeErrorMessage(raw) || (status !== undefined && status >= 500)) {
      return CODE_TO_SAFE_MESSAGE[code];
    }
  }

  // Server errors: only pass through explicitly safe messages; never leak raw 5xx text
  if (status !== undefined && status >= 500) {
    if (raw && !isUnsafeErrorMessage(raw) && raw.length <= 200) {
      return raw;
    }
    if (code && CODE_TO_SAFE_MESSAGE[code]) return CODE_TO_SAFE_MESSAGE[code];
    return fallback;
  }

  if (!raw || isUnsafeErrorMessage(raw)) {
    if (code && CODE_TO_SAFE_MESSAGE[code]) return CODE_TO_SAFE_MESSAGE[code];
    return fallback;
  }

  return raw;
}

export const DEFAULT_RECOVERY_SUGGESTIONS: readonly string[] = [
  'Should I retry this analysis?',
  'Would you like to examine another metric?',
  'Would you like to try a different date range?',
];

export function normalizeFollowUpSuggestions(raw: unknown, maxItems = 4): string[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of raw) {
    if (typeof item !== 'string') continue;
    const cleaned = item.trim();
    if (!cleaned || cleaned.length > 220) continue;
    const key = cleaned.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(cleaned);
    if (out.length >= maxItems) break;
  }
  return out;
}

export function sanitizeStreamErrorPayload(payload: {
  message?: unknown;
  code?: string;
  correlation_id?: string;
  follow_up_suggestions?: unknown;
}): { message: string; code?: string; correlationId?: string; followUpSuggestions: string[] } {
  const code = typeof payload.code === 'string' ? payload.code : undefined;
  const correlationId =
    typeof payload.correlation_id === 'string' ? payload.correlation_id : undefined;
  const context: ErrorContext =
    code && /AI_PROVIDER|MODEL/i.test(code)
      ? 'ai_provider'
      : code && /DATABASE|SQL/i.test(code)
        ? 'database'
        : 'stream';
  const normalized = normalizeFollowUpSuggestions(payload.follow_up_suggestions);
  return {
    message: sanitizeErrorMessage(payload.message, context, { code }),
    code,
    correlationId,
    followUpSuggestions: normalized.length ? normalized : [...DEFAULT_RECOVERY_SUGGESTIONS],
  };
}
