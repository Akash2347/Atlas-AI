# Atlas AI — Provider Routing, Dashboard Visualization & Currency Consistency Fix Report

## 1. Root Cause of Provider-Routing Failure

Full inspection of the SQL-generation routing chain identified five compounding root causes:

1. **Silent `GeminiClient()` default in `GeminiSQLGenerator`**: `agent/gemini_qwen_pipeline.py` previously initialized `self.provider = provider or GeminiClient()`, silently routing requests to Google Gemini whenever a provider was unset or falsy.
2. **Stale in-memory workspace cache**: `web_api/server.py` loaded `USERS.sql_selection(user_id)` only once when creating a `Workspace` in `_workspaces[user_id]`; `agent_for(ws)` never re-synchronized against the persisted DB selection, and `Workspace` defaulted to `NVIDIA_MODEL`.
3. **Legacy NVIDIA/OpenAI defaults & unmigrated DB records**: `config.py`, `db/models.py`, and `auth/user_store.py` defaulted `sql_provider` to `"nvidia"` and returned stale persisted `"nvidia"`/`"openai"` values from SQLite without migrating them to a supported provider.
4. **No centralized SQL provider router**: `AtlasPipeline.__init__` instantiated provider classes directly from an inline 4-provider dict (`nvidia`, `gemini`, `amd`, `openai`).
5. **Frontend optimistic/stale provider UI**: `Settings.tsx` and `Layout.tsx` defaulted to `'nvidia'` / `'z-ai/glm-5.3'`, queried `/api/model/health?provider=openai`, and `App.tsx` updated `overview` optimistically without re-confirming `/api/model`.

---

## 2. Final Provider-Routing Architecture

Only **two** SQL generation providers are supported:
1. **AMD Token Lab** (`amd`) — `DeepSeek-V4.1-Flash` (default, using OpenAI-compatible `/chat/completions` HTTP transport).
2. **Google Gemini** (`gemini`) — configured Gemini model.

Key architectural guarantees:
- **Single authoritative factory (`create_sql_provider()` in `agent/gemini_qwen_pipeline.py`)**: Accepts only `"amd"` and `"gemini"`. Raises `ValueError` for any unsupported provider. Never silently falls back from AMD to Gemini or Gemini to AMD.
- **Per-request persisted synchronization (`_sync_workspace_provider()` in `web_api/server.py`)**: `agent_for(ws)` and `/api/overview` always synchronize with `USERS.sql_selection(user_id)` and invalidate `ws.agent` immediately if the persisted provider or model changed.
- **Automatic legacy migration (`auth/user_store.py`)**: Legacy persisted `"nvidia"` or `"openai"` rows are transparently migrated to the configured supported default on read; `PUT /api/model` rejects unsupported providers with HTTP 400.
- **Backend-confirmed Settings UI (`frontend/src/pages/Settings.tsx`, `Layout.tsx`, `App.tsx`)**: Displays only AMD Token Lab and Google Gemini with live configuration/connection status from `/api/model/health` and confirms persisted selection via `/api/model`.
- **Local Qwen pipeline preserved**: Schema discovery, enrichment, and result interpretation continue using local Qwen unchanged.

---

## 3. NVIDIA / OpenAI Configuration Removal

Removed across backend, frontend, config templates, and tests while preserving generic HTTP helpers (`_post_json` / `_get_json`) used by AMD Token Lab:
- Removed `NVIDIAClient` and `OpenAIClient` from `agent/gemini_qwen_pipeline.py`.
- Removed `NVIDIA_*` and `OPENAI_*` configuration variables from `config.py` and `.env.example` (local `.env` was not modified).
- Updated default `sql_provider` to `"amd"` (`DeepSeek-V4.1-Flash`) in `db/models.py`, `auth/user_store.py`, and `web_api/server.py`.
- Removed NVIDIA NIM and OpenAI cards, dropdown items, and `/api/model/health?provider=openai` calls from `Settings.tsx`, `Layout.tsx`, `Chat.tsx`, and `api.ts`.
- Removed obsolete `tests/test_openai_provider.py` and updated `tests/test_provider_selection.py`.
- Retained `OPENAI_API_KEY` / `NVIDIA_API_KEY` patterns strictly inside `web_api/error_handling.py` and `frontend/src/lib/errorSanitizer.ts` for secret redaction.

---

## 4. Layout Problems Identified and Fixed

- **Widget header toolbar overflow (`frontend/src/components/dashboard/WidgetCard.tsx`)**:
  - Previously used a rigid single-row flex header with a `shrink-0` 10-control toolbar (chart `<select>` + action icons), causing controls to overflow out of 4-col/6-col cards or crush titles.
  - Fixed with `flex min-w-0 flex-wrap items-start justify-between gap-2`, `min-w-[120px] flex-1` title block, wrapping toolbar (`flex max-w-full flex-wrap items-center justify-end gap-0.5`), and constrained `<select className="max-w-[145px] truncate">`.
- **Card clipping & grid overflow (`WidgetCard.tsx`, `index.css`)**:
  - Removed `overflow-hidden` from KPI cards (using a rounded-t-xl top accent strip instead) and added `relative min-w-0` to all widget cards and `.chart-workspace` / `.chart-toolbar` / `.chart-select` / `.chart-canvas` so controls and inline editors stay inside their containers without clipping.
- **Filter dropdown stacking (`frontend/src/components/dashboard/DashboardFilterBar.tsx`)**:
  - Raised category dropdown popovers to `z-40` with `min-w-[180px] max-w-[260px]` and added `Escape` key dismissal so menus float cleanly above surrounding cards and charts.

---

## 5. Chart Color System Implemented

Created `frontend/src/lib/chartPalette.ts` and wired it into `ChartRenderer` (`frontend/src/components/ResultView.tsx`):
- **Primary metallic & business palette**:
  - Platinum `#DCE1E8`, Silver `#A7B0BB`, Gold `#D4AF37`, Bronze `#B8794B`, Teal `#42BFA3`, Blue `#548ED8`, Slate `#78879A`.
- **Extended deterministic palette**: 16 distinct tones for charts with >7 dynamically discovered series/categories (no hardcoded dataset names, no random assignment).
- **Consistent cross-chart mapping (`buildSeriesColorMap`)**: Preserves the exact same color for each category/series when switching across bar, horizontal bar, grouped bar, stacked bar, line, multi-line, area, stacked area, pie, and donut charts.
- **Single-series categorical differentiation**: Single-series bar and horizontal bar charts now color each category bar via `<Cell>` using the same deterministic map as pie/donut charts (e.g., Project A → Platinum, Project B → Silver, Project C → Gold).
- **Theme contrast & readability**: Subtle slate borders/line contrast adjustments on light backgrounds for Platinum/Silver, padded bottom legends (`paddingTop: '8px'`), readable dark/light axis ticks, and hover cursor highlighting.

---

## 6. Currency Selection and Conversion Fixes

Root causes of USD appearing in Project Sales Summary while INR was selected:
1. **Default `ATLAS_DEFAULT_CURRENCY` (`INR`) was never converted in dashboards**: `create_dashboard()`, `hydrate_dashboard()`, and `refresh_dashboard()` in `agent/dashboard/orchestrator.py` set `display_currency = "INR"` without calling `apply_dashboard_currency()` unless the user had already saved an explicit override.
2. **Suffixed sales columns (`total_sales_usd`, `net_sales_usd`) were misclassified as `unknown`**: `_MONETARY_SALES` in `web_api/formatters.py` and `MONETARY_SALES` in `frontend/src/utils/format_number.ts` anchored `$` right after `sales`, failing to match trailing currency codes (`_usd`, `_inr`, `_eur`, etc.).
3. **Metadata currency column & header tags**: Converted `display_rows` left source `currency: "USD"` cells unchanged and table headers kept stale `USD` suffixes.

Fixes implemented:
- `create_dashboard()`, `hydrate_dashboard()`, `refresh_dashboard()`, and `drilldown_widget()` in `agent/dashboard/orchestrator.py` now always apply the active display currency (`pref["display_currency"] or ATLAS_DEFAULT_CURRENCY`) from immutable raw `rows` into `display_rows` (zero double-conversion).
- When all monetary columns convert cleanly, `display_rows` updates any `currency`/`currency_code` metadata column to the target currency while keeping raw `rows` untouched.
- If exchange rates are unavailable, conversion is never fabricated: original source values and currency remain displayed alongside a clear warning banner in `DashboardCanvas.tsx` and `DashboardTableWidget.tsx`.
- Updated `_MONETARY_SALES` (`web_api/formatters.py`) and `MONETARY_SALES` (`frontend/src/utils/format_number.ts`) to recognize currency-suffixed sales columns (`total_sales_usd`, etc.).
- Updated `/api/dashboards/{id}/export` (`web_api/server.py`) to fall back to `ATLAS_DEFAULT_CURRENCY` when `converted=true`.
- Updated `DashboardTableWidget.tsx` to pass `isConverted` to `formatMetricLabel()`, stripping stale `USD` suffixes when INR is displayed.

---

## 7. Files Changed

### Backend
- `config.py`
- `.env.example`
- `db/models.py`
- `auth/user_store.py`
- `agent/gemini_qwen_pipeline.py`
- `agent/dashboard/orchestrator.py`
- `web_api/server.py`
- `web_api/formatters.py`

### Frontend
- `frontend/src/lib/chartPalette.ts` *(new)*
- `frontend/src/lib/api.ts`
- `frontend/src/App.tsx`
- `frontend/src/pages/Settings.tsx`
- `frontend/src/pages/Chat.tsx`
- `frontend/src/components/Layout.tsx`
- `frontend/src/components/ResultView.tsx`
- `frontend/src/components/dashboard/WidgetCard.tsx`
- `frontend/src/components/dashboard/DashboardFilterBar.tsx`
- `frontend/src/components/dashboard/DashboardTableWidget.tsx`
- `frontend/src/components/dashboard/DashboardCanvas.tsx`
- `frontend/src/utils/format_number.ts`
- `frontend/src/index.css`

### Tests
- `tests/test_provider_routing_and_currency.py` *(new)*
- `tests/test_provider_selection.py` *(updated)*
- `tests/test_openai_provider.py` *(removed — obsolete)*
- `frontend/tests/chart-palette-and-currency.test.mjs` *(new)*

---

## 8. Tests Executed and Actual Results

### Backend (`pytest`)
Command:
```powershell
.\.venv\Scripts\python.exe -m pytest --basetemp=.pytest_tmp tests/test_provider_routing_and_currency.py tests/test_provider_selection.py tests/test_currency.py tests/test_dashboard_currency.py tests/test_error_sanitization_security.py tests/test_security_audit_remediation.py tests/test_dashboard_e2e_and_security.py tests/test_email_workflow.py -v
```
Result: **46 passed, 0 failed** (14.64s).

### Frontend (`node --test`)
Command:
```powershell
cd frontend; node --experimental-strip-types --test tests/chart-palette-and-currency.test.mjs tests/chart-rendering.test.mjs tests/dashboard-rendering.test.mjs tests/semantic-formatting.test.mjs tests/error-sanitization.test.mjs tests/streaming.test.mjs tests/schema-rendering.test.mjs
```
Result: **32 passed, 0 failed**.

### Frontend Production Build
Command:
```powershell
cd frontend; npm run build
```
Result: **`tsc -b && vite build` succeeded with 0 errors**.

---

## 9. Failed or Skipped Tests

- **`frontend/tests/metric-rendering.test.mjs` (9 pre-existing failures)**: Expects legacy `"Technical diagnostics"` / `"Authorize this interpretation and rerun original question"` UI markup that was previously removed from `ChatMessage.tsx` prior to this task. Unrelated to our changes.
- **`tests/test_atlas_v2_api.py` (skipped for live run)**: Requires a live reachable external SQL model endpoint; offline provider-routing and SSE streaming tests were verified deterministically with mocked HTTP transports in `tests/test_provider_routing_and_currency.py` and `tests/test_error_sanitization_security.py`.

---

## 10. Remaining Issues and Limitations

1. **Screenshot visual inspection**: No screenshot attachment was present in the user message payload, so layout fixes were derived from a complete source audit of `WidgetCard.tsx`, `DashboardFilterBar.tsx`, `DashboardCanvas.tsx`, `ResultView.tsx`, and `index.css` and verified via React SSR tests and production build.
2. **Legacy persisted chat currency**: Ordinary non-dashboard chat responses that were persisted in SQLite before this change retain their original saved text; newly executed queries and all hydrated/refreshed/created dashboards apply the active display currency consistently.
3. **Live AMD Token Lab / Gemini credentials**: Actual end-to-end live SQL generation depends on valid `AMD_API_KEY` / `GEMINI_API_KEY` values in the user's local `.env` (left untouched).
