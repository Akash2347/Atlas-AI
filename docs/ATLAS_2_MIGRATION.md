# Atlas 2.0 migration

The [architecture restoration notes](ARCHITECTURE_RESTORATION.md) supersede this
historical document for exploratory-only policy, primary OmniSQL generation,
operation safeguards and paginated full results. Measurements below are historical.

The current source policy supports only Microsoft SQL Server and Excel (.xlsx/.xls).
Existing non-MSSQL connection records and CSV uploads are retained as disabled
sources; they are not relabelled, deleted or automatically connected. CSV result
export remains supported. Save/activation endpoints enforce this policy as well
as the UI. Internal historical compiler/connector fixtures remain for regression
coverage, without advertising additional active source integrations.

SQL Server port 0 selects the normal default or named-instance endpoint; an
explicit port remains explicit. Windows authentication uses the account running
the backend. No credentials, existing .env values or database rows are rewritten.
Inactive relationship/key metadata is retained but excluded from runtime proof;
new metadata submissions still reject unknown sources and columns. Existing chat
results remain readable. Plans must pass the current schema/definition checks,
and the plan-cache configuration version includes the supported-source policy.

Keep the existing `.env`, SQLite application database, uploaded files, saved
connections and encryption/signing keys. Do not replace these with sample files.
No existing application tables are dropped. On API startup, a new
`analytical_metadata` table is created in `APP_DB_PATH` when absent.

## Behavior changes

- The normal `DataAgent.ask()` path uses requirements and analytical IR, rather
  than the legacy SQL/Excel planner retry loops. Legacy `QueryPlanner` proposal
  methods remain importable; a legacy executable proposal cannot bypass the IR
  through the orchestrator. The existing SQL executor remains a safety-checked
  infrastructure API.
- The optional intent experiment, benchmark script and setup document are
  removed. Its former tests now assert removal and strict integrated-IR
  validation. Existing historical benchmark CSV data is retained and unused.
- Exploratory mode is the only analytical policy. Deterministic verification
  remains mandatory; material unknown definitions and ambiguous sources still
  request evidence. Low-risk assumptions are disclosed in the result.
- Common complete count/aggregation/grouping/listing grammars are deterministic.
  Questions outside those grammars use the existing schema model for one combined
  requirements/graph proposal, with bounded repair only when necessary.
- Schema advisory cache keys now include authorization context. Old entries are
  not deleted; a previously cached advisory may be regenerated.
- Excel text dates can be parsed only with an explicitly supplied ISO
  `YYYY-MM-DD` declaration. Invalid inputs remain NULL and are disclosed. Pandas
  missing dates serialize as JSON null, not the string `NaT`.
- The execution boundary refreshes SQL physical metadata. A changed schema
  invalidates the agent's metadata/plan/compilation caches; retry the analysis.

## API compatibility and clarification

Existing authenticated endpoints and SSE `progress`, `answer`, `error` contracts
remain. `/api/chat/ask` additionally accepts:

```json
{"question":"clarification answer","chat_id":123,"resume_id":"id from prior result"}
```

The React client sends `resume_id` for the preceding clarification. Saved partial
state lives in the private SQLite chat result and can be recovered after an engine
restart. The server restores it only from an authenticated user's owned chat;
scope, identifier, schema version and expiry are checked again. Plan and
compilation caches are in memory and do not survive restart.

Result envelopes add `clarification`, `verification`, `provenance`, `assumptions`,
`limitations` and `performance`. Private pending state and candidate audit details
are excluded from the public SSE result. No raw model thoughts are displayed.

## Explicit business metadata

Authenticated `GET` and `PUT /api/analytical-metadata` manage per-user definitions,
relationships and declared spreadsheet keys. A PUT replaces that user's metadata
and increments its version. Metadata is user-attested; it is not business truth
inferred by a model.

The JSON structure is:

```json
{
  "definitions": {"definition-id": "An explicit user-provided definition"},
  "relationships": [],
  "keys": []
}
```

A relationship has `left` and `right`, each containing a `source` object
(`kind`, `source_id`, `table`) and a list of physical `columns`. A key contains
`source` and `columns`. Use the exact discovered identifiers. SQL keys come from
database inspection. Spreadsheet keys are accepted only after uniqueness and
non-NULL checks against the complete current dataframe, and are rechecked when
metadata is applied. Relationships are never invented from similar names.

## Configuration

`.env.example` documents the added budgets and cache TTLs. Defaults are three
reasoning calls, one SQL fallback proposal, three active candidates, a 120-second
analysis budget, 3,000 reasoning output tokens, a 600-second plan-cache TTL, and a
24-hour clarification expiry. The analysis budget includes schema/source work in
the orchestrator. Ollama waits and streaming checkpoints honor the remaining
budget. Network database driver calls have the cancellation limits described in
the implementation report.

Schema understanding, authentication, saved connection formats, chat storage,
email support, query auditing and result rendering remain. No new Python or npm
dependency was required. Existing SQLGlot was reused (version 29.0.1 tested).

`SQL_REPAIR_ATTEMPTS` remains a compatibility setting for direct legacy proposal
calls. It does not add retries to the verified orchestrator's shared budgets.

## Clause provenance and request deadlines (IR 2.1)

New analytical proposals carry deterministic `question_clauses` and requirement
`source_clause_ids`. Requirement evidence may paraphrase the request. Version 2.0
saved plans remain readable; only recoverable provenance migrates, and unsafe
cached plans regenerate. Clarification state is rechecked against the resumed
question and current schema before execution.

There is no default overall analysis deadline. Configurable model-operation,
stalled-stream and database safeguards remain, together with explicit user
cancellation and bounded model/repair counts. Keep the existing `.env`; no overall
timeout increase is required. Settings in `.env.example` control the individual
operation safeguards, reasoning context/keep-alive and process-local model
concurrency. Backend errors and cancellations terminate the SSE stream with typed
metadata consumed by the updated frontend.

Compiler cache version 2.7 invalidates artifacts predating qualified grouping
reference repairs, independent entity-metric factorization, native DATETRUNC and
SQL Server Boolean value/predicate lowering. Historical
plans remain readable and must pass all current verification before execution.
New model proposals project column references in join nodes. Computations remain
available in following derive/project nodes; legacy typed join expressions remain
readable. This prevents a generated ON predicate from replacing an entity key.

See the [planning reliability fix report](PLANNING_RELIABILITY_FIX.md) for the
complete file manifest, configuration, measurements, tests and remaining limits.
