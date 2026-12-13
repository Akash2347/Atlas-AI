# Atlas AI: Gemini + Qwen architecture

```text
React chat
   │ question + connected source IDs
   ▼
FastAPI /api/chat/ask
   │
   ▼
DataAgent
   ├─ live schema inspector + TTL cache
   └─ AtlasPipeline
       ├─ Qwen: verified schema context (physical metadata remains authoritative)
       ├─ Gemini: structured SQL + source selection
       ├─ Query evaluator: original question vs generated SQL
       ├─ SQL verifier: sqlglot, dialect, identifiers, joins, read-only policy
       ├─ Python SQLExecutor / file-backed SQLite adapter
       └─ Qwen: grounded answer + validated bar/line recommendation
              │
              ▼
       ResultStore snapshot → existing table / pivot / chart UI
```

## Request lifecycle

1. The current authenticated workspace supplies live MySQL, SQL Server, Excel, or CSV sources.
2. Metadata is inspected dynamically and cached with explicit refresh support.
3. Qwen may add descriptions only for identifiers present in physical metadata; unresolved meaning stays unresolved.
4. Gemini receives the original question, source dialect, actual schema, constraints, and relationship evidence. It returns one structured read-only SQL query.
5. The evaluator reviews logical coverage. The deterministic verifier checks syntax, dialect, identifiers, join evidence, capabilities, and read-only safety before execution.
6. Python executes verified SQL. File sources are loaded into an isolated in-memory SQLite adapter; no model executes data access.
7. Qwen sees only the original question, verified SQL, columns, and actual returned rows. Numeric claims are checked against those rows. Chart columns and type are validated before the frontend receives them.

## Changed surface

- Retained: authentication, source management, schema inspection, SQL safety, SQL execution, file upload/loading, result snapshots, pagination/export, pivot logic, and the existing chart renderer.
- Added: `agent/gemini_qwen_pipeline.py` and `tests/test_gemini_qwen_pipeline.py`.
- Replaced active orchestration: `agent/orchestrator.py` now delegates to the Gemini/Qwen pipeline instead of the prior planner/reasoning graph.
- Updated: `config.py`, `.env.example`, `web_api/server.py`, `web_api/formatters.py`, `frontend/src/lib/api.ts`, and `frontend/src/components/ResultView.tsx`.
- Removed: the obsolete local SQL-model packaging file and active local SQL-model configuration.

## Configuration

Set these values in `.env` or the process environment:

```text
GEMINI_API_KEY=...
GEMINI_MODEL=...
OLLAMA_HOST=http://127.0.0.1:11434
QWEN_MODEL=...
```

Timeouts and bounded SQL attempts are configurable with `GEMINI_TIMEOUT_SECONDS`, `QWEN_TIMEOUT_SECONDS`, and `ATLAS_SQL_GENERATION_MAX_CALLS`.

## Limitations

The current frontend has bar and line chart components, so recommendations for other chart types are rejected rather than rendered incorrectly. Live MySQL, SQL Server, Excel, and CSV integration requires the configured drivers, credentials, and running Qwen/Gemini services; the repository test covers the same execution boundary with an in-memory SQLite fixture.
