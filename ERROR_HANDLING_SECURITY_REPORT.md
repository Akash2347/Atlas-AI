# Atlas AI — Error Handling & Security Report

## 1. Centralized Error-Handling Architecture

Atlas AI now enforces **defense-in-depth error sanitization** across both the FastAPI backend and React/TypeScript frontend:

1. **Request Correlation Middleware (`web_api/server.py`)**:
   - Every HTTP request is assigned a unique `correlation_id` (`req_<12-hex>`) on `request.state.correlation_id` and returned in the `X-Correlation-ID` response header (including 413 wire-level upload rejections and SSE streams).
2. **Centralized FastAPI Exception Handlers (`web_api/error_handling.py`)**:
   - `StarletteHTTPException`: preserves HTTP status codes, sanitizes `detail` against internal/technical/secret patterns, logs 5xx and sanitized 4xx events server-side with `correlation_id`, and returns a backwards-compatible payload:
     ```json
     {
       "detail": "<safe user message>",
       "error": {
         "code": "<STABLE_ERROR_CODE>",
         "category": "<category>",
         "message": "<safe user message>",
         "correlation_id": "req_..."
       }
     }
     ```
   - `RequestValidationError`: translates Pydantic validation errors into clean, actionable HTTP 422 messages referencing only the field name and constraint (never echoing raw input values such as passwords or internal Pydantic stack/schema details).
   - `Exception` (catch-all): classifies unexpected exceptions (`ModelGatewayError`, `BudgetExceeded`, SQLAlchemy/DBAPI/SQLite errors, SMTP errors, domain errors, and unknown exceptions) into stable internal error codes and appropriate HTTP status codes (never converting failures into 200 OK).
3. **Formatter & Pipeline Sanitization (`web_api/formatters.py`, `agent/orchestrator.py`, `agent/dashboard/orchestrator.py`, `agent/gemini_qwen_pipeline.py`)**:
   - `public_dashboard()` sanitizes per-widget `error` strings before returning dashboard payloads.
   - `public_result()` sanitizes `answer` and suppresses `description` when `result["error"]` is set.
   - `DataAgent` (`agent/orchestrator.py`) no longer exposes Python exception class names (`({type(exc).__name__})`) in `schema_errors` and sanitizes Qwen/schema enrichment errors.
   - `DashboardOrchestrator` (`agent/dashboard/orchestrator.py`) no longer exposes Python exception class names in failed widget `error` fields.
4. **Frontend Sanitization Layer (`frontend/src/lib/errorSanitizer.ts`, `frontend/src/lib/api.ts`)**:
   - `request()` and `streamQuestion()` normalize every non-OK response, network error, and SSE `error` event through `sanitizeErrorMessage()` / `sanitizeStreamErrorPayload()`, throwing `AtlasApiError` (`status`, `code`, `correlationId`).
   - Every frontend page and component renders only sanitized messages, and `App.tsx` wraps the application in a top-level `AppErrorBoundary` so uncaught React render failures show the generic safe fallback instead of a blank screen or raw JS error.

---

## 2. Files Changed

### Backend
- **`web_api/error_handling.py`** *(new)* — Secret redaction (`redact_sensitive`), unsafe-text detection (`is_unsafe_error_text`), message sanitization (`sanitize_user_message`), exception classification (`classify_exception`), redacted structured logging (`log_server_error`), and centralized FastAPI exception handlers (`install_exception_handlers`).
- **`web_api/server.py`** — Installed centralized exception handlers, added per-request `X-Correlation-ID` middleware and 413 middleware envelope, sanitized `/api/schema` errors, hardened `/api/chat/ask` SSE error handling across all failure stages, and removed raw `"Check the backend error log"` / exception-type branching.
- **`web_api/formatters.py`** — Sanitized `public_dashboard` widget errors and `public_result` error payloads.
- **`agent/orchestrator.py`** — Removed Python exception class names from `schema_errors`, added redacted server-side warning logs, and sanitized `schema_builder.last_errors`.
- **`agent/dashboard/orchestrator.py`** — Replaced `Widget execution failed ({type(exc).__name__}).` with a safe user-facing message.
- **`agent/gemini_qwen_pipeline.py`** — Hardened `_gateway_error()` to run `redact_sensitive()` on third-party provider responses and avoid unredacted `LOG.exception` traceback dumps.

### Frontend
- **`frontend/src/lib/errorSanitizer.ts`** *(new)* — Centralized frontend error sanitizer, `AtlasApiError`, unsafe-pattern detector, context-aware safe messages, and SSE error payload sanitizer.
- **`frontend/src/lib/api.ts`** — Integrated `AtlasApiError`, `sanitizeErrorMessage`, and `sanitizeStreamErrorPayload` into `request()` and `streamQuestion()`, plus safe handling of malformed SSE JSON frames and network failures.
- **`frontend/src/App.tsx`** — Added top-level `AppErrorBoundary` and sanitized chat rename/delete error toasts.
- **`frontend/src/pages/Chat.tsx`** — Sanitized chat load errors, SSE error events, catch-block stream errors, incomplete stream notices, and email account load errors.
- **`frontend/src/pages/Auth.tsx`** — Sanitized authentication errors (`auth` context) while preserving invalid-credentials feedback.
- **`frontend/src/pages/Sources.tsx`** — Sanitized database connection, warning, upload, and file deletion errors.
- **`frontend/src/pages/Schema.tsx`** — Sanitized schema load errors and per-source `schema.errors` alerts.
- **`frontend/src/pages/Settings.tsx`** — Sanitized model provider switching errors.
- **`frontend/src/pages/Email.tsx`** — Sanitized SMTP account list/add/delete/default errors.
- **`frontend/src/components/EmailCompose.tsx`** — Sanitized email send errors.
- **`frontend/src/components/DatabaseConfigModal.tsx`** — Sanitized connection test/save, knowledge load, upload, replace, confirm, discard, inspect, remove-source, and delete-learned errors.
- **`frontend/src/components/SchemaSidebar.tsx`** — Sanitized sidebar schema load errors.
- **`frontend/src/components/ResultView.tsx`** — Sanitized server pagination errors.
- **`frontend/src/components/dashboard/DashboardCanvas.tsx`** — Sanitized currency switch, layout save, filter refresh, widget refresh, widget add, and drilldown errors.
- **`frontend/src/components/dashboard/WidgetCard.tsx`** — Sanitized rendered `widget.error` text.
- **`frontend/src/components/Layout.tsx`** — Caught and sanitized model switcher errors instead of leaving unhandled rejections.

### Tests
- **`tests/test_error_sanitization_security.py`** *(new)* — Backend regression and security test suite (8 tests).
- **`frontend/tests/error-sanitization.test.mjs`** *(new)* — Frontend sanitization, `request()`, and `streamQuestion()` security test suite (5 tests).

---

## 3. Error Categories and Safe Messages

| Internal Error Code | Category | Default HTTP Status | Safe User-Facing Message |
| :--- | :--- | :---: | :--- |
| `INTERNAL_ERROR` | `internal` | 500 | `Something went wrong while processing your request. Please try again.` |
| `AI_PROVIDER_ERROR` | `ai_provider` | 502 | `Atlas AI couldn't complete your request. Please try again.` |
| `AI_PROVIDER_TIMEOUT` | `ai_provider` | 504 | `Atlas AI took too long to respond. Please try again.` |
| `AI_PROVIDER_RATE_LIMIT` | `ai_provider` | 429 | `Atlas AI is temporarily busy. Please wait a moment and try again.` |
| `DATABASE_ERROR` | `database` | 502 | `We couldn't retrieve your data. Please try again.` |
| `DATABASE_CONNECTION_ERROR` | `database_connection` | 422 | `We couldn't connect to the database. Please check your connection settings and try again.` |
| `SCHEMA_ERROR` | `schema` | 502 | `We couldn't inspect the database schema. Please try again.` |
| `FILE_UPLOAD_ERROR` | `upload` | 400 / 500 | `We couldn't process this file. Please check the file and try again.` |
| `AUTH_SESSION_EXPIRED` | `auth` | 401 | `Your session has expired. Please sign in again.` |
| `AUTH_INVALID_CREDENTIALS` | `auth` | 401 | `Invalid email or password.` *(or safe `AuthError` message)* |
| `VALIDATION_ERROR` | `validation` | 400 / 422 | Preserved actionable validation message (e.g., missing field, unsupported format) |
| `PAYLOAD_TOO_LARGE` | `validation` | 413 | Preserved size limit message (e.g., `Document exceeds the 20 MB upload limit.`) |
| `RATE_LIMITED` | `rate_limit` | 429 | `Too many requests. Please wait a moment and try again.` |
| `EMAIL_DELIVERY_ERROR` | `email` | 502 | `We couldn't send the email right now. Please check your email settings and try again.` |
| `ANALYSIS_TIMEOUT` / `ANALYSIS_DEADLINE` | `timeout` | 504 | `The request took too long to complete. Please try again.` |
| `STREAM_ERROR` | `stream` | SSE `error` | `Something went wrong while processing your request. Please try again.` |

---

## 4. Logging and Redaction Strategy

Server-side errors are logged through `log_server_error()` on the `atlas.errors` logger with:
- `correlation_id` (matching the `X-Correlation-ID` response header and JSON/SSE error payload)
- `code` and `category`
- `stage` (e.g., `http_request`, `sql_generation`, `sql_execution`, `schema_discovery`, `email_send`, `chat_ask_stream_timeout`)
- `provider` and `operation` (where safe)
- `exception_type`, redacted error detail, and redacted Python traceback

Before any error text or traceback is logged, `redact_sensitive()` strips:
- Environment secrets (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `NVIDIA_API_KEY`, `AMD_API_KEY`, `WEB_SESSION_SECRET`, `ATLAS_ENCRYPTION_KEY`, `DATABASE_URL`, `DB_PASSWORD`, `SMTP_PASSWORD`)
- Authorization / Cookie / `X-API-Key` headers and standalone `Bearer` / `Basic` tokens
- Provider API key formats (`sk-...`, `nvapi-...`, `AIza...`, `gsk_...`, `ghp_...`, `xox...`)
- SQLAlchemy / URI database connection strings (`postgresql://...`, `mysql+pymysql://...`, `mssql+pyodbc://...`, `sqlite:///...`) and ODBC `PWD=`/`UID=` segments
- JSON/key-value password, secret, token, and encryption-key fields

---

## 5. Streaming Error Handling

`/api/chat/ask` protects all stages of SSE execution:
- **Before streaming starts**: Authentication, chat ownership, request validation, and duplicate-request conflicts are handled by the centralized FastAPI exception handlers with `X-Correlation-ID`.
- **Pipeline returned `result["error"]`** (SQL generation, SQL execution, Qwen interpretation, model gateway failure): Logs redacted diagnostics with `correlation_id`, maps provider/model/gateway errors to `AI_PROVIDER_ERROR` and SQL/DB errors to `DATABASE_ERROR`, persists only the sanitized assistant message, and emits `event: error` (never `event: answer`).
- **Timeouts (`BudgetExceeded` and SSE queue deadline)**: Logs with `correlation_id` and stage, cancels pending work, and emits a terminal `event: error` with `correlation_id`.
- **Unexpected worker exceptions**: Classifies and logs redacted traceback + `correlation_id`, persists `"⚠️ " + sanitized.message`, and emits `event: error` with `code` and `correlation_id`.
- **Frontend SSE reader (`streamQuestion`)**: Sanitizes every `event: error` payload via `sanitizeStreamErrorPayload()`, converts malformed SSE JSON into a sanitized `error` event, and ensures incomplete streams display a clear error notice rather than appearing successful.

---

## 6. Regression and Security Tests — Actual Results

### Backend (`pytest`)
Command:
```powershell
.\.venv\Scripts\python.exe -m pytest --basetemp=.pytest_tmp tests/test_error_sanitization_security.py tests/test_security_audit_remediation.py tests/test_email_workflow.py tests/test_dashboard_e2e_and_security.py tests/test_knowledge_security_audit.py tests/test_provider_selection.py -v
```
Result: **33 passed, 0 failed** (12.33s), including all 8 new tests in `tests/test_error_sanitization_security.py`:
- `test_secret_redaction_strips_keys_tokens_passwords_and_dsns` — PASSED
- `test_unsafe_detector_catches_technical_and_preserves_validation` — PASSED
- `test_unhandled_database_exception_never_exposes_sql_or_dsn_and_logs_correlation_id` — PASSED
- `test_provider_auth_failure_sanitized_in_http_and_logs` — PASSED
- `test_streaming_errors_sanitized_for_provider_sql_and_result_error` — PASSED
- `test_validation_messages_preserved_for_input_files_size_and_auth` — PASSED
- `test_public_dashboard_and_result_sanitize_internal_errors` — PASSED
- `test_smtp_failure_sanitized_in_email_send` — PASSED

### Frontend (`node --test` & production build)
Command:
```powershell
cd frontend; node --experimental-strip-types --test tests/error-sanitization.test.mjs tests/streaming.test.mjs tests/schema-rendering.test.mjs tests/dashboard-rendering.test.mjs
```
Result: **19 passed, 0 failed** (3.6s), including all 5 new tests in `frontend/tests/error-sanitization.test.mjs` and all 7 tests in `frontend/tests/streaming.test.mjs`.

Production build:
```powershell
cd frontend; npm run build
```
Result: **`tsc -b && vite build` succeeded with 0 errors** (built in 14.77s).

---

## 7. Remaining Error-Leakage Risks & Recommendations

1. **Direct file-download browser navigation (`window.open('/api/results/{id}/export')`)**:
   - In `WidgetCard.tsx` and `ResultView.tsx`, CSV exports open in a new browser tab directly against `/api/results/{id}/export` or `/api/dashboards/{id}/export`. Because of our centralized FastAPI exception handlers, any 404/500 JSON response is already sanitized on the backend; however, a user clicking an expired export link will see raw JSON in the new tab rather than an in-app toast. Converting exports to `fetch()` + blob download in a future iteration would give an even cleaner UX.
2. **Legacy persisted chat history rows**:
   - Historical error messages already stored in SQLite prior to this change (e.g., older `"Check the backend error log. Reference: ..."` messages) remain in the database until deleted or overwritten. `ChatMessage.tsx` renders persisted assistant `msg.content` directly as Markdown; if historical DB rows contain pre-existing raw errors, an optional one-time migration or read-time sanitization in `/api/chats/{chat_id}` can clean them up.
3. **Browser developer console logs**:
   - `ChartErrorBoundary.componentDidCatch` in `ResultView.tsx` still logs `error.name` and `error.message` to `console.error` for client-side chart debugging (never rendered in the DOM). This is intentional for developer diagnostics and does not expose backend secrets.
4. **Live integration tests (`tests/test_atlas_v2_api.py`)**:
   - Running `tests/test_atlas_v2_api.py` requires a live reachable SQL provider (currently failing in this local environment because the configured NVIDIA model endpoint returns 404). The offline security and API test suites verified all error-sanitization paths deterministically.
