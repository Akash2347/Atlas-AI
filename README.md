# Atlas AI 2.0 — Technical Reference

## 1. Project Overview

Atlas is a local-first analytical assistant. A React/TypeScript single-page client talks to a FastAPI backend. Authenticated users can connect SQL databases or upload Excel/CSV files, ask questions in natural language, inspect results, and optionally email a result. Gemini generates SQL through its configured API and local Qwen builds schema context and interprets actual results. It stores accounts, source credentials, chat history, and result pages use temporary disk-backed snapshots.

This document describes source and configuration files discovered outside `artifacts/`, `data/`, tests, caches and build outputs. Function inventories are exhaustive at module level only where explicitly indexed; individual helpers are grouped by subsystem because the repository contains hundreds of functions. See coverage limitations below.

## 2. Project Goals and Capabilities

- Inspect live schema and route questions to SQL Server, MySQL, Excel or CSV sources.
- Translate requests into a structured analytical representation, verify constraints, compile/execute safely, and validate the result.
- Preserve authenticated per-user chats, connections and metadata; stream progress and answers.
- Paginate/export results, and draft/send emails with optional spreadsheet attachments.
- Support business metric definitions and optional ontology-backed proposals, with user authorization for inferred interpretations.

## 3. Technology Stack

Python 3, FastAPI/Pydantic, SQLAlchemy, SQLite, Pandas/openpyxl/xlrd, sqlglot, Ollama, React 18, TypeScript, Vite, Tailwind CSS, Recharts, and browser EventSource/fetch APIs. Exact Python dependencies are listed in `requirements.txt`; frontend packages and commands in `frontend/package.json`.

## 4. Complete System Architecture

The API module `web_api/server.py` owns routes, sessions, per-user workspaces, background chat execution and SSE formatting. `agent/orchestrator.py` coordinates schema inspection, planning, verification and execution. Connectors inspect/read supported sources; compiler, verification, security and executor packages mediate analytical work. Frontend pages call the API client in `frontend/src/lib/api.ts`.

## 5. Architecture Diagrams

```mermaid
flowchart LR
 U[User] --> UI[React pages and components]
 UI -->|JSON / multipart / SSE| API[FastAPI routes]
 API --> AUTH[Signed cookie and UserStore]
 API --> WS[Per-user Workspace]
 WS --> ORCH[DataAgent orchestrator]
 ORCH --> META[Live schema inspector + cache]
 ORCH --> QWEN[Local Qwen schema/result model]
 ORCH --> GEMINI[Gemini SQL model]
 GEMINI --> EVAL[Independent query evaluator]
 EVAL --> VERIFY[Deterministic SQL verifier]
 VERIFY --> EXEC[Python SQL execution]
 EXEC --> DB[(SQL Server / MySQL)]
 EXEC --> SHEETS[(Pandas DataFrames)]
 API --> HIST[(SQLite chats / accounts / connections)]
 API --> STORE[(Result snapshots)]
 API --> UI
```

```mermaid
sequenceDiagram
 participant B as Browser
 participant A as FastAPI
 participant D as DataAgent
 participant P as Planner/reasoner
 participant C as Connector/executor
 B->>A: POST /api/chat/ask (question, chat id)
 A->>A: authenticate, create/own chat, register cancellation
 A-->>B: SSE progress events
 A->>D: ask(question, history, scope, authorization)
 D->>D: inspect/cache schema and select source
 D->>P: construct and verify analytical plan
 P-->>D: verified plan / clarification
 D->>C: compile and execute supported operation
 C-->>D: rows and execution metadata
 D->>D: verify result contract and persist snapshot
 D-->>A: plan and result
 A->>A: format answer, persist message
 A-->>B: SSE answer, end
```

## 6. Complete Request Lifecycle

For chat, the browser posts a validated question and optional chat/request identifiers. The authenticated route creates or checks chat ownership, registers a cancellation event and streams progress. A worker serializes long-running work per workspace and calls `DataAgent.ask`. The agent discovers/caches live schema, asks Qwen for verified schema context, asks Gemini for SQL, evaluates and deterministically verifies it, then executes it locally. Qwen interprets the actual result and recommends a validated chart. Large result sets are stored as snapshots; the existing table, pivot and chart UI consumes the response. Clarifications and errors are also persisted/streamed; cancellation propagates through the worker.

## 7. Backend Architecture

- `web_api/server.py`: HTTP boundary, request models, session authentication, origin checks, workspace locks, endpoints, SSE and error response shaping.
- `agent/orchestrator.py`: `DataAgent` caches inspected schema, handles source selection and dispatch, and coordinates verified execution.
- `agent/gemini_qwen_pipeline.py`: Qwen schema evidence, Gemini SQL, independent evaluation, deterministic verification, execution dispatch and grounded result/chart interpretation.
- `agent/verification/*`: reusable result invariants retained for result snapshots; the old planning/compilation path is no longer active.
- `security/*`: SQL read-only/identifier validation, parameter binding and question coverage.
- `connectors/*`, `execution/*`: source access and execution.
- `auth/*`, `memory/*`, `email_service/*`, `metadata/*`: persistence and supporting services.

`DataAgent` key methods: `build_schema_context` inspects and caches source metadata; `refresh_schema` invalidates and rebuilds it; `ask` delegates to `AtlasPipeline`; `_activity` reports progress. `_retryable_sql_error` remains as a compatibility helper for typed SQL failures.

## 8. Frontend Architecture

`frontend/src/main.tsx` mounts the app; `App.tsx` resolves session and coordinates pages, chats, sources and navigation. `components/Layout.tsx` supplies navigation shell; `pages/Auth.tsx`, `Overview.tsx`, `Chat.tsx`, `Sources.tsx`, `Schema.tsx`, `Email.tsx` implement user workflows. Chat components render messages, compose requests, result tables/pivots and metric definitions. `lib/api.ts` centralizes backend calls and types; `lib/pivot.ts`, `lib/utils.ts`, and `utils/format_number.ts` provide presentation helpers. `index.css` and root Tailwind/PostCSS configuration style the app. `index.html`, Vite and TypeScript configs define the build.

## 9. AI/LLM Architecture

Gemini is configured with `GEMINI_API_KEY` and `GEMINI_MODEL` for SQL generation. Qwen runs through the configured local Ollama endpoint with `QWEN_MODEL` for schema evidence and result interpretation/chart selection. Outputs are parsed as structured JSON and checked against inspected schema, deterministic SQL safety, relationship evidence and grounded-result rules. Models are never database authorities: only verified SQL and actual execution results are presented.

## 10. Database and Data-Source Architecture

SQLAlchemy connectors support configured MSSQL/MySQL. Schema inspection reads tables, columns, keys and metadata; source routing selects among connected sources. Excel connector loads workbook sheets/CSV into Pandas. SQLite stores users, chats, saved database credentials, email accounts and business metadata; `APP_DB_PATH` selects its path. Result snapshots are separate, temporary artifacts. Uploaded files default to `data/web_uploads/<user-id>` and are capped at 15 MiB.

## 11. API Documentation

All routes below are defined in `web_api/server.py`. Except `/api/health`, endpoints use the signed `analyst_session` cookie. Pydantic request validation applies where a body model is declared; ownership is checked for chats/results/accounts. FastAPI supplies validation errors; route-specific errors use HTTPException.

| Method | Route | Purpose / input and output |
|---|---|---|
| GET | `/api/health` | Health, model names and semantic diagnostics. |
| GET/PUT | `/api/analytical-metadata` | Read/save business metadata; PUT validates definitions against inspected schema. |
| POST | `/api/analytical-metadata/authorize-inference` | Authorize selected inspected ontology interpretation. |
| GET | `/api/auth/me` | Current authenticated user. |
| POST | `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout` | Create session, authenticate, clear cookie. |
| GET | `/api/overview` | Counts, models and connected sources. |
| GET | `/api/database-types`, `/api/databases` | Supported types and user's saved connections/status. |
| POST | `/api/databases` | Save and test a connection. |
| POST | `/api/databases/{connection_id}/connect` | Reconnect saved source. |
| POST | `/api/databases/{connection_id}/disconnect` | Disconnect active source. |
| DELETE | `/api/databases/{connection_id}` | Delete saved source; `env` is protected. |
| GET/POST | `/api/files` | List uploads/sheets; upload multipart spreadsheet/CSV. |
| DELETE | `/api/files/{filename}` | Delete user's uploaded file. |
| GET/POST | `/api/chats` | List or create chats. |
| GET/PATCH/DELETE | `/api/chats/{chat_id}` | Read, rename, or delete owned chat. |
| GET | `/api/schema?refresh=` | Inspect schema and semantic hints. |
| GET | `/api/schema/progress` | Current schema progress. |
| GET/PUT | `/api/schema/layout` | Read or save per-user, per-scope Plain View ERD workspace layout preferences (table positions, viewport, panel state). |
| POST | `/api/chat/stop` | Cancel matching request id. |
| POST | `/api/chat/ask` | Validated question; returns SSE progress/answer/error/cancelled events. |
| GET | `/api/results/{result_id}?page=&page_size=` | Authenticated result page. |
| GET | `/api/results/{result_id}/export` | Stream CSV for owned snapshot. |
| GET/POST | `/api/email/accounts` | List or save SMTP account. |
| DELETE | `/api/email/accounts/{account_id}` | Delete owned account. |
| POST | `/api/email/accounts/{account_id}/default` | Select default sender. |
| GET | `/api/email/draft/{chat_id}/{message_id}` | Draft email from owned result and question. |
| POST | `/api/email/send` | Validate recipients and send selected result. |

## 12. Complete File-by-File Documentation

The source inventory below is grouped by responsibility. Function-level details reside in each module's documented callable inventory in section 13; exhaustive parameter-by-parameter documentation of every helper was not established in this pass.

### Backend files

- `config.py`: environment loading, defaults and bounds for models, timeouts, caches, result sizes, feature flags and paths.
- `web_api/server.py`: all routes/models/security/workspace and SSE lifecycle described above.
- `web_api/formatters.py`: public schema/result shaping and grounded answer formatting.
- `agent/orchestrator.py`: DataAgent request coordination and retry classification.
- `agent/gemini_qwen_pipeline.py`: Qwen schema evidence, Gemini SQL, evaluator, verifier, execution and result interpretation.
- `agent/schemas.py`: Pydantic contracts for plans, queries and responses.
- `agent/schema_understanding.py`, `agent/metadata_summary.py`: retained compatibility helpers; the active schema path is in `gemini_qwen_pipeline.py`.
- `agent/query_history.py`: records generated query diagnostics.
- `agent/cancellation.py`, `agent/runtime/execution_budget.py`: cooperative cancellation and bounded operation budgets.
- `agent/runtime/structured_output.py`: structured model output parsing/normalization.
- `agent/runtime/result_store.py`: temporary paginated/exportable result snapshots.
- `agent/runtime/reasoning_cache.py`: retained bounded cache utility.
- `agent/runtime/model_diagnostics.py`: model/runtime diagnostics.
- `agent/sql_*.py`, `agent/semantic_sql_guard.py`: SQL dialect/capability checks, normalization, alias/identifier repairs and execution guard context.
- `agent/verification/*.py`: retained result verifiers used by result snapshots; old planning/compiler modules are no longer on the request path.
- `connectors/*.py`: SQLAlchemy/legacy SQL and spreadsheet adapters; database credential store; connection diagnostics.
- `execution/*.py`: guarded SQL and Pandas execution.
- `security/*.py`: SQL reference errors, question coverage, parameterization and read-only/dialect validation.
- `metadata/schema_inspector.py`: dynamic SQL and dataframe metadata discovery and caching.
- `auth/user_store.py`: SQLite users, password hashing and authentication; `auth/__init__.py` package marker.
- `memory/chat_history.py`: SQLite chat/message ownership, persistence, listing and cleanup.
- `email_service/*.py`: SMTP account persistence/encryption, grounded draft generation, message/table/spreadsheet assembly and SMTP delivery.
- `agent/__init__.py`, and package `__init__.py` files under runtime, reasoning, verification, compilation, connectors, execution, metadata, email_service: package markers/re-exports.

### Frontend files

- `frontend/src/main.tsx`: React entry/mount.
- `frontend/src/App.tsx`: session bootstrap and top-level page/chat state.
- `frontend/src/lib/api.ts`: typed API requests, SSE and response contracts.
- `frontend/src/lib/pivot.ts`, `utils.ts`, `utils/format_number.ts`: pivot and display helpers.
- `frontend/src/pages/*.tsx`: Auth, overview, chat, source management, schema explorer and email workflows.
- `frontend/src/components/*.tsx`: layout, controls, chat composer/message, result/pivot views, metric definition and email composition.
- `frontend/src/index.css`: global styles.
- `frontend/index.html`: browser document root.
- `frontend/vite.config.ts`: Vite and React build/dev setup.
- `frontend/tsconfig.json`: TypeScript compiler settings.
- `frontend/package.json`, `package-lock.json`: scripts, exact dependency resolution and package metadata.
- `frontend/tailwind.config.js`, `postcss.config.js`: CSS tooling.

### Scripts and root configuration/docs

- `tools/ensure_ollama.py`: checks/ensures local Ollama model availability.
- `scripts/*.py`: benchmark, replay, profiling, diagnostic and live-validation entry points; these are operator tools, not imported request handlers.
- `setup_windows.bat`, `start_website.bat`: Windows setup/start launchers.
- `requirements.txt`, `requirements-database-drivers.txt`: Python dependency manifests.
- `pytest.ini`: pytest discovery/configuration.
- `docs/*.md`: implementation/migration, restoration, test plan, measured evidence, performance and historical repair investigation reports; these record development evidence and are not runtime configuration.
- `QUERY_RELIABILITY_FIX.md`: root-level reliability notes.
- Existing `README.md` was replaced by this technical reference.

## 13. Function and Method Documentation

Important callable surfaces and call relationships:

- `web_api/server.py:security_headers` is framework-registered middleware; it checks mutation origins and adds security/cache headers.
- `_current_user` is injected by FastAPI `Depends` on protected routes; verifies signed cookie age and reloads user from `UserStore`.
- `workspace` and `agent_for` are called by source/schema/chat routes; they create per-user mutable state and lazily construct `DataAgent` snapshots.
- `health`, `overview`, CRUD handlers, `schema_get`, `chat_ask`, result handlers and email handlers are called by HTTP routing (not ordinary Python callers). See exact methods/routes in section 11.
- `DataAgent.build_schema_context` calls the schema inspectors; `ask` delegates to `AtlasPipeline`, which coordinates Qwen schema evidence, Gemini SQL, evaluation, deterministic verification, SQL execution and Qwen result interpretation.
- Connector methods are called by schema inspector and executor. `SQLAlchemyConnector.get_schema_metadata` supports inspection; `execute_select`/`iter_select` are consumed by SQL execution. `ExcelConnector.load_all` feeds workspace sheet data and `ExcelExecutor`.
- `SQLExecutor.execute` validates and dispatches SQL execution; `ExcelExecutor.execute` validates/executes dataframe plans. Security validators and parameterizer are called on SQL paths before connector execution.
- Metadata functions are called by schema/planning/verification and metadata API routes. `UserStore`, `ChatHistory`, `DatabaseStore`, `EmailAccountStore` methods are invoked by corresponding API handlers.
- Frontend `App` calls `api.me`, `overview`, `chats` and navigation actions; pages/components call typed methods from `lib/api.ts`; API client calls map to section 11 routes.

Callable inventory can be inspected directly with `rg '^\s*(async )?def |^class ' agent web_api connectors execution metadata security auth email_service memory scripts tools *.py`; nested callbacks and decorator-registered functions are also present. The repository has hundreds of helpers, so exact call-site maps and every individual parameter/return/error contract are not reproduced here.

## 14. Cross-File Function Dependency Map

```text
HTTP route registration (web_api/server.py)
  -> _current_user / UserStore, ChatHistory, DatabaseStore, EmailAccountStore
  -> workspace / agent_for
  -> DataAgent.ask
     -> build_schema_context -> metadata.schema_inspector
     -> AtlasPipeline
        -> Qwen schema evidence (physical metadata is authoritative)
        -> Gemini structured SQL
        -> independent evaluator
        -> sqlglot/security verifier
     -> SQLExecutor -> security validators/parameterizer -> connector
        OR in-memory SQLite adapter for Excel/CSV DataFrames
     -> Qwen grounded answer/chart -> ResultStore
  -> web_api.formatters -> ChatHistory -> SSE response
Browser App/pages -> frontend/src/lib/api.ts -> routes above
```

Functions without direct call sites are not comprehensively enumerated. Framework endpoints, middleware, callbacks, CLI scripts and decorators are registered/invoked dynamically; static call search can therefore undercount use.

## 15. Data Flow and Important Data Structures

- API request bodies use Pydantic classes in `web_api/server.py` (`ChatInput`, credentials/source/email payloads); question length is bounded, source dialects are constrained, and analysis mode is normalized.
- Planner contracts live in `agent/schemas.py`; structured model strings are parsed and validated before use.
- Schema context contains `sql.databases` and `excel` mappings with tables/columns/dialect/source metadata and optional semantic hints.
- Analytical plans/IR represent sources, transformations, expressions, constraints and outputs; verifiers bind requested semantics to plan and compiled artifact.
- SQL query objects carry dialect/database/SQL/parameters; SQL validation and parameter binding precede execution.
- Results expose rows, columns, counts, truncation and metadata; large sets are represented by an authenticated result id/page endpoint.
- SSE events carry progress plus answer/error/cancelled and a terminal end event.

## 16. Configuration and Environment Variables

`config.py` loads project `.env` with process environment taking precedence. Important names: `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_TIMEOUT_SECONDS`, `OLLAMA_HOST`, `QWEN_MODEL`, `QWEN_TIMEOUT_SECONDS`, bounded SQL-attempt settings, result page/batch/TTL settings, `APP_DB_PATH`, connection settings, `WEB_SESSION_SECRET`, `WEB_SECURE_COOKIES`, `WEB_ORIGINS`, and `ATLAS_DEBUG_ERRORS`. Secret values are intentionally not documented.

## 17. Dependencies

Python runtime packages are defined in root `requirements.txt`; optional drivers in `requirements-database-drivers.txt`. Frontend runtime/dev packages and scripts are defined in `frontend/package.json` and pinned transitively by `package-lock.json`. Node and Python version constraints should be taken from the local environment; no root pyproject manifest is present in the inspected inventory.

## 18. Installation and Setup

On Windows, run `setup_windows.bat`; configure `.env` locally without committing secrets. Install Python requirements and frontend dependencies (`npm install` in `frontend`). A live database, Gemini API key/model, and local Qwen Ollama model are needed for live analysis. SQLite app storage and upload directories are created as required.

## 19. Running the Project

Backend: `python -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000`.
Frontend: `cd frontend; npm run dev -- --configLoader runner`.
Production frontend: `npm run build`; preview with `npm run preview`. `start_website.bat` is the retained Windows launcher. Health endpoint is `/api/health`.

## 20. Error Handling and Recovery

Input validation returns client errors; auth/ownership failures use 401/404. Connection failures are diagnosed without returning credentials. File uploads have extension/size/read checks and failed files are removed. Analytical clarifications avoid unsafe execution. Model SQL/plan repair is bounded and only selected statement/identifier errors are retryable. Cancellation and execution budgets reach workers; unhandled chat failures are logged by reference while raw SQL/data are withheld from UI unless local debug is enabled. Result snapshots expire and unavailable/foreign results return 404.

## 21. Security and Authentication

Session cookies are signed, HttpOnly, SameSite=Lax, optionally Secure and expire after seven days. User records are reloaded from SQLite on each request. API writes check Origin/fetch metadata; response headers disable sniffing and API caching. Chat, results and source/email records are user-scoped. Database/email credentials are stored through dedicated persistence/encryption code. SQL uses read-only validation, identifier binding and parameters. Upload names are normalized and per-user paths are used. Deployment should configure a strong `WEB_SESSION_SECRET`, secure cookies under HTTPS, and allowed `WEB_ORIGINS`.

## 22. Known Limitations and Unresolved Areas

The app supports the source types and operations encoded in active connectors/executors; unsupported statistical/spreadsheet operations produce clarifications. Inferred business semantics remain proposals and can require explicit authorization. Local model availability and quality affect model-assisted paths. Static inspection cannot establish runtime deployment state, all model prompts' behavior under every response, or external database capabilities. This README intentionally omits generated evidence/data directories and tests.

## 23. Native AI-Powered BI Dashboards

Atlas AI includes a native BI Dashboard feature integrated directly into the existing chat interface, schema discovery, SQL generation/verification/repair pipeline, and multi-user persistence layer without requiring a mandatory BI registry or semantic layer.

### Architecture & Workflow
1. **Strict Dashboard Intent Detection (`agent/dashboard/intent.py`)**: Deterministic-first classifier (zero LLM calls on ordinary queries) distinguishing `dashboard_create`, `dashboard_modify`, `dashboard_refresh`, `dashboard_retrieve`, `dashboard_explain`, `dashboard_discussion`, `ordinary_chart_or_table`, and `ordinary_analysis`. Ordinary analytical questions, chart/table requests, and conceptual questions about dashboards bypass the dashboard planner completely.
2. **Selective Dynamic Data Profiling (`agent/dashboard/profiler.py`)**: Dynamically ranks relevant tables and columns for the request and runs read-only, dialect-aware (`mssql`, `mysql`, `sqlite`/Excel/CSV) aggregate SQL validated via `validate_select()`. Profiles row counts, nulls, distinct/duplicate counts, numeric ranges/aggregates, temporal spans/missing periods, categorical top-K distributions (excluding sensitive PII/secret columns), and FK cardinality/orphan/fanout metrics. Results are cached per owner/source/structural fingerprint in `dashboard_profile_cache` with TTL and automatic schema-change invalidation.
3. **Targeted Data Inspection (`agent/dashboard/inspector.py`)**: Performs bounded, aggregate-first read-only probes (strict row cap, sensitive column & PII redaction) when profiling leaves grain or join ambiguity, and asks for clarification rather than inventing unsupported metrics.
4. **Analytical SQL Correctness Guard (`agent/dashboard/sql_guard.py`)**: Extends `SQLVerifier` with AST + cardinality checks for parent-measure double counting across `1:N` joins, `1:N`–`1:N` chasm traps, grouping grain mismatches, division-by-zero (`NULLIF`) warnings, and post-execution sanity checks. Diagnostics feed directly into the existing `AtlasPipeline` repair loop.
5. **Dynamic Dashboard Planning & Pipeline Reuse (`agent/dashboard/planner.py`, `agent/dashboard/orchestrator.py`)**: Builds a minimized schema + compact profile payload (excluding unrelated tables and raw sensitive values), plans a Pydantic-validated `DashboardPlanSpec` using the user's configured SQL provider, and executes each widget through `AtlasPipeline.execute_analytical_query()` (`GeminiSQLGenerator` → `validate_sql_structure` → `SQLVerifier` → `validate_analytical_sql` → `SQLExecutor` → `ResultStore`). Supports bounded widget concurrency and isolated partial widget failure rendering.

### Persistence & Database Migrations (`memory/dashboard_store.py`)
Created automatically inside `DB_PATH` (`data/chat_history.db`), separate from `ResultStore` snapshots:
- `dashboards`: tenant/owner metadata, conversation (`chat_id`), message linkage, idempotent `request_id` unique index, active version.
- `dashboard_versions`: immutable versioned specs, filters, and layouts.
- `dashboard_widgets`: normalized widget definitions, verified SQL/parameters, visualization config, layout, drill-down config, and `ResultStore` reference (`last_result_id`).
- `dashboard_permissions`: owner/editor/viewer role-based access control.
- `dashboard_refresh_history`: refresh audit log with widget success/failure counts and duration.
- `dashboard_profile_cache`: owner- and source-isolated selective profiling cache.
- `dashboard_filter_cache`: tenant-, user-, datasource-, dashboard-, widget-, version-, and normalized-filter-isolated result pointer cache (reusing owner-verified `ResultStore` snapshots) with explicit `bypass_cache` invalidation on manual refresh.
- `dashboard_user_preferences`: per-user, per-dashboard display currency and optional reporting-date rate preference (`(dashboard_id, user_id)` primary key) so one user's currency switch never alters another user's view.

### Dashboard REST API (`web_api/server.py`)
All routes require authenticated session cookies and verify ownership/role via `DashboardStore.authorize()`:
- `GET /api/dashboards` — list user-accessible dashboards (optional `?chat_id=`).
- `GET /api/dashboards/{dashboard_id}` — fetch authorized dashboard with hydrated `ResultStore` rows (optional `?version=`).
- `PATCH /api/dashboards/{dashboard_id}` — persist title, description, filters, layout, chart-type, or widget edits as a new version (`editor`+), or switch per-user `display_currency`/`rate_date` presentation-only (`viewer`+, zero SQL/LLM).
- `POST /api/dashboards/{dashboard_id}/refresh` — dependency-scoped, filter-cached, bounded-concurrent widget refresh with `changed_filter_ids`, `bypass_cache`, `request_version`, and automatic cancellation of superseded filter refreshes (single-SELECT + `WITH` CTE + verified `N:1` `EXISTS` parameterized SQL injection, zero LLM calls on standard filter changes).
- `POST /api/dashboards/{dashboard_id}/widgets` — plan, verify, execute, and append a new widget (`editor`+).
- `POST /api/dashboards/{dashboard_id}/widgets/{widget_id}/drilldown` — execute a verified parameterized drill-down query.
- `GET /api/dashboards/{dashboard_id}/versions` & `POST /api/dashboards/{dashboard_id}/restore/{version_number}` — list and restore versions.
- `POST /api/dashboards/{dashboard_id}/permissions` — grant `viewer`/`editor` access (`owner` only).
- `GET /api/dashboards/{dashboard_id}/export` — export authorized dashboard widgets as CSV (supports `?converted=true` to export in the user's active display currency with rate provenance headers).
- `DELETE /api/dashboards/{dashboard_id}` — soft-delete dashboard (`owner` only).

### Native React Frontend (`frontend/src/components/dashboard/`)
- `DashboardCanvas.tsx`, `WidgetCard.tsx`, `DashboardKpiWidget.tsx`, `DashboardTableWidget.tsx`, `DashboardFilterBar.tsx`, and `AddWidgetModal.tsx` render natively inside `ChatMessage.tsx` reusing `ChartRenderer`, `compatibleCharts`, semantic number/currency formatting (`format_number.ts`), and CSV export.
- Dynamic presentation selection (`AtlasPipeline._resolve_widget_presentation` + `resolveEffectiveWidgetType`) automatically renders single-row scalars as top-strip KPI cards (never single-bar charts), selects line/multi-line for time series, horizontal bars for long labels, grouped bars for multi-measure breakdowns, and tables for wide/non-numeric results.
- Consistent Indian & international number formatting (`₹6.35 crore` / `₹25 lakh` / `₹75,000` across KPI cards, chart Y-axes, chart tooltips, and dashboard/drill-down tables with exact underlying values on hover tooltips and raw numbers preserved for sorting/filtering/exports; counts stay comma-grouped like `8,012` without lakh/crore), humanized legends/titles (no raw SQL aliases), non-clipping chart margins, instant Apply-free live filtering (single/multi-select with 180 ms batching debounce, validated date ranges, immediate applied-filter chips, Reset all, `AbortController` + monotonic version stale-response guard, non-destructive `Updating` widget overlays), per-widget fullscreen view, drag/resize/reorder, drill-down modal, individual/full refresh, partial failure isolation, and whitelisted friendly progress copy.

### Configuration (`config.py`)
- `ATLAS_DASHBOARD_ENABLED` (default `true`)
- `ATLAS_DASHBOARD_MAX_WIDGETS` (default `12`)
- `ATLAS_DASHBOARD_PROFILE_TTL_SECONDS` (default `1800`)
- `ATLAS_DASHBOARD_PROFILE_MAX_TABLES` (default `8`)
- `ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE` (default `20`)
- `ATLAS_DASHBOARD_PROFILE_TOP_K` (default `10`)
- `ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT` (default `20`)
- `ATLAS_DASHBOARD_WIDGET_TIMEOUT_SECONDS` (default `60`)
- `ATLAS_DASHBOARD_MAX_CONCURRENCY` (default `3`)
- `ATLAS_DASHBOARD_INTERPRETATION_MAX_ROWS` (default `25`)

### Usage & Testing
- Trigger explicitly in chat (e.g., *"Build a dashboard for this database"*, *"Create a monthly trend dashboard"*).
- Follow-ups operate on the active conversation dashboard (*"Add a date filter"*, *"Change the department chart to a bar chart"*, *"Remove this KPI"*, *"Refresh this dashboard"*, *"Show the dashboard again"*, *"Explain the key trend in this dashboard"*, *"Which project performed best?"*, *"Compare Project A and Project B"*, *"Why did that happen?"*), while ordinary questions remain standard chat answers.
- Contextual dashboard explanations reuse persisted widget metadata and owner-verified `ResultStore` snapshots directly (skipping schema discovery, schema enrichment, SQL regeneration, and blocking local LLM calls), format values semantically (e.g. Indian crore/lakh, counts, percentages — never scientific notation, raw SQL aliases, or raw SQL), disambiguate ambiguous chart references, fall back cleanly to the normal verified SQL pipeline when new DB data is needed, and log stage-level timings (`DASHBOARD_FOLLOWUP_EXPLAIN`).
- Dynamic multi-currency conversion (`web_api/currency.py`): INR default (`₹50,909.34 crore`) with natural-language switching (`"Show all financial values in USD"`, `"Convert this dashboard to EUR"`, `"Switch back to INR"`) and dashboard header currency selector (`INR`, `USD`, `EUR`, `GBP`, `AED`, `JPY`, `CAD`, `AUD`). Uses `CompositeRateProvider([FrankfurterRateProvider, OpenERAPIRateProvider])` (live + historical `YYYY-MM-DD` rates, cached by `(provider, source, target, date)`), Decimal presentation-only conversion from immutable raw `rows` (zero SQL/LLM regeneration, zero rounding drift on repeated switches), row-level conversion before aggregation for mixed-currency datasets, clarification on unknown source currency, and international billion/million formatting for non-INR currencies.
- Backend tests: `pytest tests/test_dashboard_currency.py tests/test_currency.py tests/test_dashboard_intent.py tests/test_dashboard_followup_explain.py tests/test_dashboard_live_filtering.py tests/test_dashboard_visualization_selection.py tests/test_dashboard_profiling_and_inspection.py tests/test_dashboard_sql_guard.py tests/test_dashboard_e2e_and_security.py`
- Frontend tests: `cd frontend && node --experimental-strip-types --test tests/dashboard-rendering.test.mjs && npm run build`

## 19. Schema Explorer — Plain View Interactive ERD Workspace

The **Schema Explorer → Plain View** (`frontend/src/components/PlainView.tsx` and `frontend/src/components/erd/*`) renders discovered database schemas in a full-screen, three-pane interactive ERD workspace built on `@xyflow/react`:

- **Top Toolbar**: Back navigation, view modes (`Relationship View`, `Focus View`, `Overview View`), datasource selector (including `All Sources`), unified table/column search, connectivity-aware `Auto Layout`, `Zoom -/+`, live zoom percentage, `Fit to Screen`, `Reset View`, native browser Fullscreen toggle, and left/right panel toggles.
- **Left Database Explorer (`ErdLeftExplorer.tsx`)**: Collapsible sidebar grouped by datasource with table/column search, column & relationship counts, `Show All`/`Hide All` + per-table visibility toggles, expandable column trees (PK/FK indicators), click-to-focus tables, and click-column-to-highlight connected relationships.
- **Interactive Relationship Canvas (`ErdTableNode.tsx`, `ErdRelationshipEdge.tsx`, `erdGraph.ts`)**: Dark grid canvas with top-right `MiniMap`, composite multi-source node IDs (`sourceId:database:schema:table`), restrained colorful table card headers, collapsible cards with safe header handle fallback, column-level directional connectors, verified cardinality (`1:1` / `1:N` from discovered PKs and `unique_constraints`) visually distinct from inferred/unverified links (dashed amber), zoom-aware LOD cardinality badges, and Focus View multi-hop neighbor dimming/expansion.
- **Right Contextual Inspector (`ErdRightInspector.tsx`)**: Collapsible inspector switching dynamically across Table details (datasource, dialect, advisory description, PK/FK/unique badges, full searchable column list, clickable incoming/outgoing relationships, and honest unavailable table-stats notice), Relationship details (verification status, endpoints, cardinality), and Empty Overview/legend.
- **Per-User Layout Persistence**: `GET/PUT /api/schema/layout` backed by `schema_workspace_layouts` in `memory/dashboard_store.py` persists node positions, viewport, collapsed cards, hidden tables, and panel visibility isolated by `(tenant_id, user_id, scope_key)` without ever modifying database schemas.
- **Tests**:
  - Backend: `pytest tests/test_schema_workspace_layout.py`
  - Frontend: `cd frontend && node --experimental-strip-types --test tests/erd-workspace.test.mjs && npm run build`

## 20. Environment-Based Admin Bootstrap (`ATLAS_ADMIN_EMAILS`)

Atlas AI supports bootstrapping Organization Administrators through the `ATLAS_ADMIN_EMAILS` environment variable in `.env` without hardcoding email addresses or modifying customer database permissions:

- **Configuration**: Set `ATLAS_ADMIN_EMAILS` in `.env` to a comma-separated list of registered Atlas account email addresses (e.g., `ATLAS_ADMIN_EMAILS=admin1@company.com, admin2@company.com`). Leave empty by default.
- **Matching Rules**: Entries are trimmed of surrounding whitespace and matched case-insensitively against the authenticated user's registered account email.
- **Server-Side Enforcement**: Privileges (`is_org_admin=true`, `is_admin=true`) are applied strictly server-side during authentication, session creation/validation (`_current_user` / `/api/auth/me`), and RBAC authorization (`EnterpriseAuthService.require_admin`). Non-listed accounts retain their existing database-assigned roles, and PostgreSQL RLS policies remain intact.
- **Restart Requirement**: `.env` is loaded when the backend process starts. After adding or removing emails in `.env`, **restart the Atlas backend server** for the updated list to take effect across authentication, session checks, and Admin Panel access.

## Documentation Coverage Report

- Eligible inventory: 184 files discovered using exclusions for tests, generated outputs, caches, `artifacts/`, and `data/`.
- Files represented: 184 inventory entries at grouped subsystem level; the existing README is replaced. Individual files are named or covered by explicit directory patterns in section 12.
- Functions/methods: not exhaustively counted/documented. Core route, orchestration and subsystem call paths are summarized; hundreds of helper call signatures and direct call sites remain a coverage gap.
- Files intentionally excluded: all descendants of `artifacts/` and `data/`; tests/test directories and test-named files; virtual environments, node_modules, caches, generated build outputs, logs, databases and text/CSV run outputs.
- No-direct-call functions: no complete static dead-code inventory was established. Framework routes, middleware, callbacks and scripts may be dynamically invoked.
- Static inspection gaps: exact runtime Ollama model availability, external DB permissions/features, deployment environment values, and all dynamic call relationships.
- Coverage claim: this is a broad architectural reference, not verified exhaustive per-function documentation. Inventory may include historical docs and operator scripts; no secrets or runtime data values are reproduced.
