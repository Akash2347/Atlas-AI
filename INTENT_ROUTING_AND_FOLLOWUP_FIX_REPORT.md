# Atlas AI — Intent Routing, Analytical Request Handling & Follow-up Generation Fix Report

## 1. Root Cause of Incorrect Response Routing

When a user asked:
> *"What are the top contributors in Real Estate Sales & Cancellations Dashboard (USD)?"*

Atlas returned `"A BI dashboard is an interactive visual workspace..."` in ~0.04s with zero SQL generation, execution, or interpretation.

### Why it entered the generic response path
1. **Over-broad regex in `agent/dashboard/intent.py` (`_DISCUSSION_PATTERNS`)**:
   - Line 32 matched `^\s*(?:what\s+(?:is|are)|...)` combined with `mentions_dashboard = bool(re.search(r"\bdashboards?\b", text, re.I))`.
   - Any analytical question starting with `"What is ..."` or `"What are ..."` that included the word `"Dashboard"` (such as a named dashboard) matched `dashboard_discussion` and immediately short-circuited in `DataAgent.ask()` (`agent/orchestrator.py`) before schema inspection or SQL generation.
   - Similarly, `_DISCUSSION_PATTERNS[1]` matched `tell me about|describe|compare ... dashboard`, hijacking analytical comparison questions that referenced a dashboard.
2. **No dynamic dashboard lookup across stored dashboards**:
   - `web_api/server.py` passed only `active_dashboard = DASHBOARDS.get_latest_for_chat(chat_id, user_id)` and did not pass the user's saved dashboards (`DASHBOARDS.list_dashboards(user_id)`), so named dashboards from earlier chats or other tabs could not be dynamically resolved by title.

---

## 2. Root Cause of Follow-up Suggestions Disappearing

Both backend and frontend caused follow-up suggestions to vanish after errors or unexpected paths:

1. **Backend (`agent/followup_suggestions.py` & `web_api/server.py`)**:
   - `generate_follow_up_suggestions()` returned `[]` whenever `result.get("error")` was truthy, and no recovery-oriented follow-up generator existed.
   - Error branches in `/api/chat/ask` (`result.get("error")`, `BudgetExceeded`, inner/outer `except Exception`) emitted `event: error` without `follow_up_suggestions` and persisted `result=None` on `"⚠️ ..."` messages.
   - `generate_follow_up_suggestions(...)` in `/api/chat/ask` and `/api/chats/{chat_id}` was not wrapped in `try/except`, allowing a follow-up generation exception to abort an otherwise successful analytical answer.
2. **Frontend (`frontend/src/pages/Chat.tsx` & `frontend/src/lib/api.ts`)**:
   - `Chat.tsx` explicitly suppressed follow-ups whenever `error` was non-empty OR `lastMessage.content.startsWith('⚠️')`, permanently hiding suggestions after any failed turn.
   - `streamQuestion()` did not forward or normalize `follow_up_suggestions` on SSE `error` events, and no safe normalizer guarded against malformed/empty arrays or duplicate retry submissions.

---

## 3. Updated Request Lifecycle & Fixes

### Backend
- **`agent/dashboard/intent.py`**:
  - Narrowed `_DISCUSSION_PATTERNS` strictly to conceptual/definitional questions about BI dashboards (`"What is a dashboard?"`, `"Explain how dashboards work."`, `"Compare a dashboard vs report."`).
  - Added `resolve_referenced_dashboard()` to dynamically match user-owned dashboards by title/token overlap (zero hardcoded dashboard/widget/column names) and detect unresolved named dashboard references.
  - Added `dashboard_analysis` intent for analytical questions referencing a named or active dashboard (preserving `dashboard_explain` for explicit `"explain this dashboard"` follow-ups and `dashboard_create` for explicit creation requests).
  - Extracted parenthesized currency indicators (e.g. `(USD)`) as `requested_currency`.
- **`agent/orchestrator.py`**:
  - On `dashboard_analysis`, loads the authorized persisted dashboard (`source_ids`, active `filters`, `display_currency`, widget summaries) and passes it via `extra_context` (`analytical_context.dashboard_context`) into `self.pipeline.run(...)` so the selected SQL provider generates verified SQL, executes it, and interprets real results with Qwen.
  - On an unresolved named dashboard reference, returns a helpful clarification listing available dashboards (if any) with actionable follow-up suggestions rather than returning a generic BI explanation or inventing metrics.
  - On `dashboard_discussion`, attaches appropriate conversational `follow_up_suggestions`.
- **`agent/gemini_qwen_pipeline.py`**:
  - Added optional `extra_context: dict | None = None` to `AtlasPipeline.run()` and forwarded it to `GeminiSQLGenerator.generate(...)`.
- **`agent/followup_suggestions.py`**:
  - Added `generate_recovery_follow_up_suggestions()` producing honest, recovery-oriented suggestions (never fabricating unexecuted analytical findings).
- **`web_api/server.py`**:
  - Passes `available_dashboards=DASHBOARDS.list_dashboards(user_id)` and `correlation_id` into `agent.ask(...)`.
  - Passes `target_currency=result.get("requested_display_currency")` into `presentation_context(...)` when a dashboard analytical query carries a display currency.
  - Wraps `generate_follow_up_suggestions()` in `try/except` so follow-up failures never overwrite a successful analytical answer.
  - Attaches recovery `follow_up_suggestions` to all SSE `error` events and persisted error messages.

### Frontend
- **`frontend/src/lib/errorSanitizer.ts`**:
  - Added `DEFAULT_RECOVERY_SUGGESTIONS`, `normalizeFollowUpSuggestions()` (safely handles `null`, `undefined`, non-arrays, non-strings, empty strings, duplicates, and length caps), and extended `sanitizeStreamErrorPayload()` to always return normalized `followUpSuggestions`.
- **`frontend/src/lib/api.ts`**:
  - Extended `StreamEvent` `error` variant with `follow_up_suggestions?: string[]` and populated it during SSE parsing.
- **`frontend/src/pages/Chat.tsx`**:
  - Updated `activeSuggestions` to render normalized suggestions after successful turns AND recovery suggestions after failed/error turns (instead of hiding on `error` or `⚠️`).
  - Added `inFlightRef` guard against duplicate retry submissions and wired `"Should I retry this analysis?"` to re-run the last user question cleanly while resetting stale error/loading states.

---

## 4. Performance-Log Evidence for Analytical Routing

Verified stage-level logs emitted during `test_existing_dashboard_analytical_question_reaches_sql_execution_and_logs_stages` for `"What are the top contributors in Real Estate Sales & Cancellations Dashboard (USD)?"`:

```text
[ATLAS][REQ:fee84228-...][REQUEST_RECEIVED] correlation_id=req_e738a3a30fad chat_id=None question_chars=83
[ATLAS][REQ:fee84228-...][CONVERSATION_CONTEXT_RETRIEVAL] 0.007s correlation_id=req_e738a3a30fad chat_id=1 history_messages=0
[ATLAS][REQ:fee84228-...][INTENT_CLASSIFICATION] 0.003s intent=dashboard_analysis confidence=0.95 reason=analytical_query_on_named_dashboard target_dashboard_id=b69b8190-... unresolved_ref=None
[ATLAS][REQ:fee84228-...][DASHBOARD_CONTEXT_RETRIEVAL] 0.005s found=True dashboard_id=b69b8190-... source_ids=['real_estate_sales'] filters=1 currency=USD
[ATLAS][REQ:fee84228-...][INTENT_ROUTING] route=analytical_sql_pipeline intent=dashboard_analysis dashboard_context=b69b8190-...
[ATLAS][REQ:fee84228-...][SQL_GENERATION_ATTEMPT_1] 0.000s status=SUCCESS
[ATLAS][REQ:fee84228-...][SQL_VERIFICATION] 0.007s status=SUCCESS
[ATLAS][REQ:fee84228-...][SQL_EXECUTION] 0.026s status=SUCCESS
[ATLAS][REQ:fee84228-...][QWEN_INTERPRETATION] 0.014s status=SUCCESS
[ATLAS][REQ:fee84228-...][RESULT_SERIALIZATION] 0.000s status=SUCCESS
[ATLAS][REQ:fee84228-...][RESPONSE_COMPLETION] 0.148s correlation_id=req_e738a3a30fad state=completed
```

---

## 5. Files Changed

### Backend
- `agent/dashboard/intent.py`
- `agent/orchestrator.py`
- `agent/gemini_qwen_pipeline.py`
- `agent/followup_suggestions.py`
- `web_api/server.py`

### Frontend
- `frontend/src/lib/errorSanitizer.ts`
- `frontend/src/lib/api.ts`
- `frontend/src/pages/Chat.tsx`

### Tests
- `tests/test_intent_routing_and_followups.py` *(new)*
- `frontend/tests/followup-and-retry.test.mjs` *(new)*

---

## 6. Test Scenarios and Actual Results

### Backend (`pytest`)
Command:
```powershell
.\.venv\Scripts\python.exe -m pytest --basetemp=.pytest_tmp tests/test_intent_routing_and_followups.py tests/test_dashboard_intent.py tests/test_followup_suggestions.py tests/test_dashboard_followup_explain.py tests/test_provider_routing_and_currency.py tests/test_error_sanitization_security.py tests/test_dashboard_currency.py -v
```
Result: **70 passed, 0 failed** (13.49s), including:
- `test_analytical_dashboard_question_never_routes_to_generic_discussion` — PASSED
- `test_existing_dashboard_analytical_question_reaches_sql_execution_and_logs_stages` — PASSED
- `test_unresolved_named_dashboard_asks_clarification_instead_of_generic_explanation` — PASSED
- `test_followup_suggestions_survive_sql_failure_provider_auth_failure_and_followup_exception` — PASSED
- All 24 tests in `tests/test_dashboard_intent.py` — PASSED
- All 7 tests in `tests/test_followup_suggestions.py` — PASSED
- All 14 tests in `tests/test_dashboard_followup_explain.py` — PASSED

### Frontend (`node --test` & production build)
Command:
```powershell
cd frontend; node --experimental-strip-types --test tests/followup-and-retry.test.mjs tests/error-sanitization.test.mjs tests/streaming.test.mjs tests/chart-palette-and-currency.test.mjs tests/dashboard-rendering.test.mjs
```
Result: **23 passed, 0 failed** (3.28s).

Production build (`npm run build`): **`tsc -b && vite build` succeeded with 0 errors** (8.96s).

---

## 7. Failed or Skipped Tests

- No tests in the executed backend (70/70) or frontend (23/23) suites failed or were skipped.
- Live external LLM integration tests (`tests/test_atlas_v2_api.py`) were not run against live APIs; SQL generation, verification, execution, and Qwen interpretation were verified end-to-end with controlled fixtures and mocked model gateways.

---

## 8. Remaining Limitations

1. **Multi-dashboard ambiguous partial names**: If a user has two dashboards with nearly identical titles (e.g., `"Sales Dashboard 2025"` and `"Sales Dashboard 2026"`) and asks about `"Sales Dashboard"`, `resolve_referenced_dashboard()` picks the highest token-coverage match rather than prompting a disambiguation choice between ties.
2. **Pre-existing legacy error rows in chat history**: Older error messages persisted in SQLite before this fix have `result=None`; `Chat.tsx` now falls back to `DEFAULT_RECOVERY_SUGGESTIONS` for them automatically so suggestions still appear on reload.
