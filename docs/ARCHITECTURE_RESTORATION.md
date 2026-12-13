# Atlas architecture restoration and validation

Development and the final regression cycle completed on 29 October 2026. This
final update reconciles preserved evidence; it starts no new model inference.
Historical implementation reports describe earlier behavior.

Current status: **37/37 applicable end-to-end scenarios passed on supported
MSSQL/Excel sources**, with **742 backend regression tests passed**. Cases 2, 21,
30, 36 and 37 correctly request clarification; the other 32 scenarios return
independently checked analytical results. Tests 31, 32 and 39 remain
**SKIPPED — User requested**. Their earlier results and all failed development
attempts remain in the raw evidence and are excluded from active acceptance.
The generated [live evidence matrix](RESTORATION_LIVE_RESULTS.md) records each
source, plan strategy, SQL strategy, execution status, correctness and timing.
These are accumulated passing results across development revisions, followed by
the final regression run; they are not one fresh 37-case run on the final revision.

The active source policy restricts sources to MSSQL and Excel (.xlsx/.xls).
Save/activation/upload boundaries and the UI enforce this policy on the running
validation backend. Historical MySQL/CSV/SQLite passes do not establish acceptance
for the supported-source policy. Final documentation was deferred until code
fixes, focused checks and the comprehensive regression run had finished.

The primary top-ten-location question passed fresh Qwen, OmniSQL, verification,
SQL Server execution and independent result comparison in 290.2 seconds. A real
Chromium check then confirmed the displayed rows, ratings, generated SQL and
verified status in 2.5 seconds. Neither captured-plan replays nor browser display
checks add extra mandatory scenario IDs.

## Analytical workflow

Discovered, authorization-scoped schema metadata feeds source resolution. Complete
schema-bound grammars can construct a typed plan without Qwen; other questions use
the configured Qwen model with the actual canonical AnalyticalPlan JSON schema.
Question clauses have server-owned stable IDs and explicit requirement associations.
Exact evidence wording is not used to establish clause coverage. Definition bindings
are checked against the question, applicable context and authoritative metadata.
Copying metadata under another model ID does not create a new unresolved definition.

The analytical dependency graph supports reuse and bounded adaptive ToT. Verification
checks schema, dependencies, types, relationship/cardinality evidence, grain,
requirements, capabilities, definitions, time and output contracts. Structural repairs
change only supported graph wiring, aliases, projections, contract facts and explicit
question operations. Every repair passes full verification again. There is no LLM judge.

For SQL, the deterministic compiler supplies an AST witness. OmniSQL receives the
verified graph, relevant schema, dialect, output fields and operations. A generated
query must pass existing read-only safety checks and supported AST normalization
against that witness. Unresolved equivalence is rejected, not accepted as similarity.
A bounded SQL repair can use diagnostics and the witness; the independently verified
compiler is the disclosed fallback. Unsupported compiler operations do not acquire
unproven equivalence by using a model. Excel compiles the same IR to Pandas.

Rows stream from SQL cursors into disk SQLite snapshots in bounded batches. Output
contracts and cross-batch uniqueness are checked before exposure. Pagination and
streaming CSV export read the same immutable snapshot, scoped to the authenticated
owner and application identity. UI page sizes are not analytical LIMITs. SQL streams
avoid mysqlconnector's default buffered cursor. Pandas source/intermediate frames
still reside in RAM. Snapshot storage requires disk space for the complete result.

## Policy and migration

Exploratory is the only policy. Legacy strict labels in requests, serialized plans
and pending clarification state migrate to exploratory; verification is retained.
Model assumptions cannot establish unknown business definitions. Ordinary previews
use inspected keys when available, disclose that key order is not chronology, and
otherwise disclose unordered selection. Ambiguous scopes and missing material
business definitions still require clarification.

The old overall ATLAS_ANALYSIS_TIMEOUT_SECONDS setting is ignored. Model and database
operations have separately configurable safeguards; request cancellation propagates
to owned Ollama reads and database iteration. Model calls and candidate/repair counts
remain bounded. A global model gate defaults to one inference at a time for limited
VRAM. Queue duration is instrumented separately. No GPU offload setting is forced.
There are no claims that legitimate resource failures have been eliminated.

Existing .env values, credentials and saved source data are preserved. Only the
reasoning output capacity was changed from 1024 to 3000 in the existing .env after
real complex output truncated at 1024 tokens. This is a generation capacity, not an
overall timeout increase. No dependencies were reinstalled and no ZIP was generated.
No Git repository was present, so Git checkpoints could not be created.

Snapshots created by older code without the owner/application metadata marker are
explicitly unavailable and must be regenerated. Existing chat messages remain
readable. Legacy explicit connector max_rows calls remain compatibility previews;
the normal chat path has no default 1000-row analytical cap.

## Modified and new files

### Configuration

Single policy, page/batch settings, model scheduling and per-operation safeguards.

- `.env`
- `.env.example`
- `config.py`

### Reasoning and model transport

Canonical structured output, exact metadata grounding, controlled model I/O, schema reuse, source resolution and targeted repair.

- `agent/llm_provider.py`
- `agent/schema_understanding.py`
- `agent/orchestrator.py`
- `agent/reasoning/analytical_ir.py`
- `agent/reasoning/requirements.py`
- `agent/reasoning/engine.py`
- `agent/reasoning/deterministic_planner.py`
- `agent/reasoning/ambiguity_resolver.py`
- `agent/reasoning/tot_controller.py`
- `agent/reasoning/graph_builder.py` — exact column lineage for repairs.

### New reasoning modules

Schema-bound relational operators, complexity evidence and executable question-operation constraints.

- `agent/reasoning/complexity.py`
- `agent/reasoning/question_operations.py`
- `agent/reasoning/schema_operators.py`
- `agent/reasoning/schema_repairs.py` — bounded repairs using inspected keys, scalar cardinality and declared entity means.
- `agent/reasoning/grain_repairs.py` — independent per-entity fact aggregations and ranking order after proven total lookups; refuses conditional/ambiguous rewrites.
- `agent/reasoning/relative_means.py` — schema-bound per-entity mean comparisons.
- `agent/reasoning/temporal_policy.py` — explicit temporal interpretation and clarification.
- `agent/reasoning/calendar_comparison.py` — typed adjacent-calendar-period comparisons without a Qwen call when the complete operation resolves from metadata.

### Compilation and verification

Primary OmniSQL proposals, deterministic certification, dataframe streaming and result checks.

- `agent/compilation/model_sql.py`
- `agent/compilation/sql_compiler.py`
- `agent/compilation/excel_compiler.py`
- `agent/compilation/dialect_registry.py` — isolated SQL Server BIT/predicate conversion, native DATETRUNC and retained internal dialect operations.
- `agent/verification/compiled_query_verifier.py`
- `agent/verification/plan_verifier.py`
- `agent/verification/result_verifier.py`
- `agent/verification/entity_grain.py` — inspected-key proofs for entity rankings.
- `agent/verification/question_constraints.py` — explicit filters, declared aggregate formulas and calendar/time omissions.
- `agent/verification/constraint_registry.py` — typed verified-formula evidence for targeted repair.
- `agent/verification/relative_means.py`, `agent/verification/temporal_verifier.py`, `agent/verification/calendar_comparison.py` — verify comparison population, temporal scope and adjacent-period correlation.
- `metadata/business_metadata.py` — preserve inactive metadata without accepting it as current evidence; new submissions remain strict.
- `security/question_coverage.py` — distinguish structural date/format arguments from parameterized data values.

### Resource management

No default overall deadline; owned snapshot pagination/export and bounded operation budgets.

- `agent/runtime/execution_budget.py`
- `agent/runtime/result_store.py`
- `agent/runtime/structured_output.py` — bounded repeated/incomplete generation handling.

### Execution

Read-only unbuffered SQL batches and dataframe result sinks; preserve explicit requested limits.

- `connectors/sqlalchemy_connector.py`
- `connectors/sql_connector.py`
- `connectors/database_store.py` — enforce MSSQL-only activation while preserving historical saved settings.
- `connectors/excel_connector.py` — accept .xlsx/.xls and release workbook handles; reject standalone CSV.
- `execution/sql_executor.py`
- `execution/excel_executor.py`

### API and UI

Authenticated pages/export, real progress/terminal events, removed mode selector and paginated tables.

- `web_api/server.py`
- `web_api/formatters.py`
- `frontend/package.json`
- `frontend/src/lib/api.ts`
- `frontend/src/pages/Chat.tsx`
- `frontend/src/pages/Sources.tsx` — MSSQL/Excel controls, retained disabled sources and automatic SQL Server ports.
- `frontend/src/pages/Overview.tsx` — correct SQL Server and Excel source labels.
- `frontend/src/components/ChatMessage.tsx`
- `frontend/src/components/ResultView.tsx`
- `frontend/tests/live-api.test.mjs`

### Tests and live harnesses

Regression coverage and authenticated disposable-source tests with independent answer oracles.

- `tests/conftest.py`
- `tests/test_atlas_v2.py`
- `tests/test_multi_database.py` — active-source policy plus retained internal dialect/connector regression coverage.
- `tests/test_clause_and_runtime_fixes.py`
- `tests/test_preview_planning_smoke.py`
- `tests/test_architecture_restoration.py`
- `tests/test_entity_metric_factorization.py` — independent expected results across SQL/dataframes, duplicate labels, missing values, and unsafe-rewrite rejection.
- `tests/test_relative_means.py`, `tests/test_temporal_policy.py`, `tests/test_calendar_comparison.py` — comparison semantics, rejected unsafe repairs and independent execution checks.
- `tests/test_sql_identity_casts.py` — proven identity casts accepted; precision-changing and otherwise unproved casts rejected.
- `scripts/validate_live_restoration.py`
- `scripts/validate_live_files.py`
- `scripts/validate_live_large_sql.py`
- `scripts/validate_live_generalization.py` — unfamiliar schemas and multiple clauses.
- `scripts/validate_local_mssql.py` — disposable SQL Server discovery, real compiler/execution and snapshot checks; separate from live model/API passes.
- `scripts/validate_live_browser.py` — real Chromium login, Excel pages/export and independently verified MSSQL top-ten display; no HTTP/model mocks.
- `scripts/report_restoration.py` — measured question/stage evidence tables.
- `scripts/profile_inference_logs.py` — aggregate existing model SDK timings without starting inference.

### Documentation

Current workflow, migration, startup and measured evidence.

- `README.md`
- `docs/ARCHITECTURE_RESTORATION.md`
- `docs/RESTORATION_LIVE_RESULTS.md`
- `docs/ATLAS_2_MIGRATION.md` — links historical migration guidance to current policy.
- `docs/INFERENCE_PERFORMANCE.md` — measured local inference, model placement, loading overhead and time-accounting limits.
- `docs/PLANNING_RELIABILITY_FIX.md` — identifies superseded policy and current validation evidence.

No source files were removed. The preview smoke test retains its assertions in
an isolated subprocess so it cannot corrupt package imports during test collection.
Old tests that asserted strict-only policy or mandatory clarification for unordered
previews now assert the explicitly requested migration and disclosure behavior.

## Verification evidence

Final backend regression: **742 passed**, one existing Starlette/httpx deprecation
warning, **46.62 seconds**. Evidence:
[`restore-final-verified-regression-316.txt`](../artifacts/restore-final-verified-regression-316.txt).
This run followed the final SQL identity-cast fix. Earlier failures and focused
checks remain preserved; no test was removed or disabled. The preview smoke test
uses real typed interfaces and retains its original assertions.

The supported-source acceptance matrix has **37 passing scenarios**: MSSQL cases
1-30, 34, 37 and 40; Excel cases 33, 35, 36 and 38. Cases 2, 21, 30, 36 and 37 are
correct clarification passes. Tests 31, 32 and 39 were explicitly skipped and were
not resumed. Independent reference queries/calculations check actual answers;
structural verification alone does not count as a passing result.

The last unfinished scenario, case 25 (sales increased compared with the previous
month), passed the real MSSQL/API path in **288.85 seconds** with eight correct
entities, zero Qwen calls and two SQL-model calls. The verified compiler fallback
was used in that API run. A subsequent check of the captured OmniSQL repair
certified and executed the model SQL against real MSSQL: eight correct rows in
1.722 seconds, with **zero new model calls**. Evidence:
`artifacts/restore-live-mssql-calendar-operator-308.txt` and
`artifacts/restore-mssql-recorded-omni-certification-314.txt`.

Across the 37 latest supported-source scenario records, 10 use certified OmniSQL
SQL, 19 use the disclosed deterministic compiler fallback after bounded model
attempts, and eight have no SQL-generation strategy (Excel or clarification).
Those records contain 25 Qwen calls and 45 SQL calls: **1.89 calls/scenario**,
including clarifications. Passing acceptance does not mean OmniSQL directly
succeeded on every SQL request.

Frontend evidence: **six stream tests passed** in 535.62 ms; **four live frontend
HTTP tests passed** in 1.75 seconds. TypeScript and the Vite production build
passed in the native Windows build run (Vite: **28.07 seconds**), with the existing
large-chunk warning. The preceding restricted build attempt failed; its log is
preserved. Evidence: `artifacts/restore-frontend-stream-final-297.txt`,
`artifacts/restore-frontend-live-excel-292.txt`, and
`artifacts/restore-frontend-build-native-298.txt`.

Real Chromium checks cover login, persisted Excel availability, MSSQL-only source
selection, the Excel-only picker, verified result display, all 26 pages of a
2505-row result, backward navigation and exact full CSV download. The separate
MSSQL browser check displays the independently verified top-ten answer, generated
T-SQL and verified status. These checks are preserved in
`artifacts/live-restoration/live-browser.json` and `live-browser-mssql.json`;
they do not add scenario IDs or claim fresh model inference.

Both .xlsx and .xls passed authenticated 2505-row query, pagination, full export
and explicit-preview checks; CSV source runs are historical. Disposable SQL Server
checks independently validate inspected relationships, compiled operations and
streaming/export ownership. No production data was changed.

Full plans, generated SQL, diagnostics, independent expected results and stage
measurements remain in `artifacts/live-restoration/`. Current acceptance uses
`live-mssql-questions.json`, `live-generalization-supported.json` and
`live-files.json`. Historical SQLite/MySQL/CSV records remain available and do not
count toward supported-source acceptance. No extra inference or full-suite rerun
was performed for this final documentation update.

## Root causes and corrections

| Failure | Root cause | Correction |
|---|---|---|
| Valid paraphrases rejected | Evidence text used as clause identity | Stable server-owned clause IDs and typed requirement associations, with missing/unknown-ID diagnostics |
| Simple requests use slow planning | Inconsistent source spelling/file handles and incomplete deterministic routing | Complete schema-bound operation grammars, collision-preserving aliases and source-scope resumption |
| Overall resource cutoff | Fixed elapsed deadline included all model and local work | No default overall deadline; separate operation safeguards, bounded calls/candidates and owned cancellation |
| Truncated/repeated structured output | Insufficient output capacity and uncontrolled repeated fragments | Actual canonical output schema, explicit truncation handling, bounded repetition monitoring and context-capacity checks |
| Repair context pressure | Repeated diagnostics and null/default wire fields | Lossless diagnostic deduplication and compact serialization; retained schema/definition evidence |
| Unnecessary join clarification | Wrong proposed keys or omitted bridge treated as missing metadata | Repair when an inspected relationship path exists; clarify genuinely absent relationships |
| Entity ranking at wrong grain | Global totals, names alone or joins repeating per-entity metrics | Inspected key/FK grain verification and local key retention for unambiguously requested entity rankings |
| Duplicate join aliases | Both equality keys projected under one name | Collapse only identical expressions or keys proved equal by the actual inner-join predicate |
| Disconnected requested metrics | Independent same-input aggregate nodes not connected to the output | Fuse compatible terminal aggregates only when their operations already exist and the output contract explicitly requests them |
| Repeated malformed graph retries | Generic graph-reference error and no previous malformed proposal in feedback | Distinct duplicate/unknown-output diagnostics, private proposal evidence and complete prior-proposal repair feedback; bind only one contract-matching graph sink |
| Aggregate expressions emitted as projection | Explicit metric/key operations placed on the wrong relational node kind | Correct the kind only for scalar aggregates, declared grouping, or a schema-proven requested entity grain; reverify the full plan |
| Ordering lost through projection | Sorted metric omitted from later projection | Private ordering carriers preserve selection and final order without extra output fields |
| Valid OmniSQL unnecessarily rejected | Identity projection/LIMIT wrappers and stale alias ownership cache | Supported AST normalization preserving complete projections, ordering and row selection |
| Undeclared SQL graph aliases | Model copied IR node IDs into SQL without a corresponding FROM alias | Unique visible-owner alias repair, followed by full schema/safety and IR equivalence certification |
| Missing implicit winner limit | Extremum question did not spell a count | Generic singular-extremum checks and verified selection repair |
| SQLite key uniqueness overclaimed | Nullable TEXT/composite primary keys treated as non-null unique identities | Inspect rowid/PK evidence and include uniqueness facts in schema invalidation |
| Independent fact metrics multiplied by joins | Raw sales/review rows joined before entity aggregation | Factor supported independent metrics by inspected entity keys and reverify grain and output contracts |
| Relative mean compared at the wrong grain | Row-weighted mean substituted for the requested entity mean | Verify the declared comparison population and preserve the complete entity roster |
| Temporal scope or baseline omitted | Missing date policy, period correlation or wrong current/prior binding | Require explicit temporal evidence and verify adjacent-period correlation; clarify unsupported ambiguity |
| Type-preserving model SQL rejected | Redundant FLOAT-to-FLOAT cast changed the normalized AST | Remove only metadata-proven identity casts; precision-changing or unproved casts remain rejected |
| Large results truncated or buffered | UI delivery size coupled to analytical result size | Bounded SQL cursor batches, disk snapshots, authenticated pagination and full streaming export |
| Frontend hangs after failure | Client waited for connection closure after terminal event | Settle on answer/error/cancelled events and report actual backend stages/heartbeats |

All repaired plans and generated SQL still pass the full verification path.
Clause associations establish provenance, not natural-language equivalence.
Unknown business definitions are never established by a model confidence score.

## Performance and correctness limits

Earlier supplied diagnostics measured Qwen at 96.864 seconds for 287 generated
tokens, including 13.474 seconds loading and 64.637 seconds evaluation. They are
historical observations, not a controlled before/after benchmark. Current Ollama
runtime reports a 5.1 GB Qwen allocation, 55%/45% CPU/GPU offloading, context 6144,
and approximately 3-4 generated tokens/second. The GTX 1650 has 4 GB VRAM. Long
canonical plans and retries remain expensive. No inference acceleration or overall
latency reduction has been demonstrated. Concurrent live test requests wait on the
single-model gate; report queue time separately from inference.

Schema/IR/AST verification establishes supported structural properties; it cannot
prove every natural-language interpretation. Independent fixtures have already
exposed valid-but-wrong interpretations, motivating explicit scalar-grain, distinct
value, ranking and complete-record checks. Unknown business semantics must not be
presented as proved. AST normalization is intentionally incomplete; safe fallback
coverage limits must be disclosed even when all selected acceptance cases pass.

## Supported operations and limits

The typed graph and compilers implement projection, filters, grouping, SUM/AVG/
COUNT/MIN/MAX, distinct counts, arithmetic, derived fields, sorting, explicit
limits, verified joins/semi/anti joins, supported date operations and windows.
Compilation does not add an analytical row cap. Hidden sorting fields stay inside
the graph/query and do not alter the output contract.

| Source | Evidence and scope |
|---|---|
| SQL Server | All 33 applicable MSSQL scenario IDs pass, including four correct clarifications; disposable connector/compiler and 2505-row snapshot/export/ownership checks also pass |
| Excel (.xlsx/.xls) | Both formats passed fresh authenticated 2505-row query, pagination, NULL, export and explicit-preview checks with zero model calls; real Chromium tested the .xlsx UI flow |

MySQL, standalone CSV and SQLite remain historical/internal test evidence. They
are not offered as active product sources. Their stored settings, uploads and
earlier results are preserved; unsupported source activation/upload is rejected.
| Other registered adapters | Existing renderers remain; no universal connector/discovery/execution compatibility claim or new live validation |

Unsupported operations fail explicitly. Examples include recursive CTE planning,
lateral/JSON/custom-function IR operations, federated SQL joins across connections,
MySQL full outer joins, non-equality dataframe joins, distinct dataframe windows,
and multi-column dataframe RANK/DENSE_RANK. Calendar date differences outside days
are not currently portable; SQLite clamped month/quarter/year addition is rejected.
SQL Server DATETRUNC requires inspected SQL Server 2022+; week-number conventions
cannot be invented. Ordered row windows need verified unique ordering. Arbitrary
SQL equivalence is not established: unsupported normalization uses bounded repair
or the explicitly disclosed verified compiler fallback.

SQL results stream in batches, but complete result verification/materialization
finishes before exposing the snapshot. Pandas inputs/intermediate frames still
require RAM. Snapshot export is streamed; formula-like text receives spreadsheet
formula protection. Snapshots have a configurable retention period and require
sufficient disk space. Native frontend-client tests do not establish browser DOM
interaction correctness; separate real Chromium checks cover the Excel result flow.
Passing structural checks does not prove all business
interpretations. The live evidence matrix records unresolved functional cases.

## Start and reproduce

From the existing project root, retain the existing .venv and .env:

```powershell
ollama list
.\.venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
```

For frontend development in a second terminal:

```powershell
cd frontend
npm.cmd run dev -- --configLoader runner
```

The API also serves the production frontend after `npm.cmd run build -- --configLoader runner`.
Run backend tests with `.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp`.
Run frontend `npm.cmd run test:stream`. Live harnesses require the isolated validation
API on port 8765 and disposable-source configuration; they must not point at a
production application profile. Full live client tests require
`ATLAS_LIVE_API_BASE=http://127.0.0.1:8765` and the file-fixture report.

## Financial Ontology v1 — 5 November 2026

The implementation is retained in the normal Atlas pipeline behind the default-off
`ATLAS_FINANCIAL_ONTOLOGY_ENABLED` flag. Automated regression and synthetic
acceptance passed. Permanent production readiness is **not certified**: the saved
SQL Server source returned `OperationalError`, and the configured Ollama service
returned `ConnectionError`. No live A–E query execution or real Qwen latency is
claimed. Existing account data, credentials, uploaded files and `.env` were preserved.

### Backup

Before source modifications, 248 source/configuration/manifest/documentation files
were archived outside the project at:

```text
C:\Users\Akash\AppData\Local\Temp\Atlas_source_20261105_134041.zip
SHA-256: 26b910a5ed87fd814c927bd0eec579b81f1694fe76a4f57a4acd07e15731f13e
```

ZIP integrity and the checksum were checked before implementation and again after
validation. The archive excludes application data, credentials, `.env`, keys,
caches, logs, temporary files, virtual environments, dependencies and build output.

### Definitions and authority

`metadata/ontology/financial.v1.json` declares pack `finance`, version `1.0.0`.
Each concept has a canonical ID, aliases, description, candidate expression
templates, required semantic operands, dependencies, units, aggregation rules,
ambiguities and assumptions. Role aliases, excluded terms and permitted unit
families are also declarative. No source/table/physical-column binding is stored
in the pack.

| Concept | Candidate interpretations |
| --- | --- |
| `finance.revenue` | Sum additive amounts, or sum unit price times quantity. Gross, net and unspecified revenue bases remain distinct. |
| `finance.gross_profit` | Sum reported gross profit, or revenue less compatible direct costs. |
| `finance.net_profit` | Sum reported net income, or revenue less direct costs and expenses, assuming complete expense coverage. |
| `finance.profit_margin` | Specified gross/net profit divided by corresponding revenue, using a ratio of totals. Zero denominator returns NULL. |

These templates are general business knowledge. They do not approve a formula for
a dataset. Existing registered definitions, trusted source descriptions/aliases,
computed columns and inspected physical measures retain their existing authority.
Approved formulas with entity-grain suffixes continue through the existing
aggregate-definition resolver. Contradictory inspected units cannot establish a
financial concept merely because a column has a familiar name.

The structured outcomes retain `VERIFIED`, `INFERRED`, `AMBIGUOUS` and `UNSUPPORTED`
semantic states, physical bindings, expressions, evidence, assumptions and an
independent `execution_authorized` decision. Ontology-generated records always
remain `INFERRED`; neither Qwen nor successful analytical/SQL verification upgrades
their business meaning. A blocked result's overall state remains `UNSUPPORTED`
while its individual inferred candidates remain available for review.

### Integration and authorization

`metric_resolution_schema` first uses the existing deterministic evidence resolver.
The ontology supplies candidates only where that evidence cannot establish the
requested meaning. Bindings are checked against inspected numeric fields, declared
aggregation constraints, units and grain. Candidate formulas are parsed through
the existing `metric_resolution_evidence` validator. Ambiguous bases and source
bindings require selection. Incompatible or missing operands remain unsupported.

`ReasoningEngine` conditionally calls the existing Qwen support-model transport
only when deterministic grounding supplies no expression. The payload contains
the original question, relevant definitions/templates, inspected schema and
trusted metadata. Strict proposals include a template expression, operand
bindings, assumptions and exact schema evidence references. Proposals cannot
invent formulas, physical fields, relationships or approval. Every proposal is
rebound and validated before the existing structured planner can use it.
Deterministically resolved and already grounded requests add no grounding call.

The existing typed IR, analytical verifier, deterministic repairs, SQL compiler,
OmniSQL certification/fallback, SQL Server/MySQL execution and Excel/CSV compiler
remain in place. Semantic outcomes also pass through source selection and the
public result formatter to the existing frontend. Cache signatures include the
pack contents, schema and policy. Current verification still runs before execution.

In chat, expand a proposed interpretation to inspect its formula, physical
operands, assumptions and missing information. **Authorize this interpretation
and rerun original question** calls the authenticated
`POST /api/analytical-metadata/authorize-inference` endpoint using the owned chat,
message and candidate IDs. The server reloads current schema, recomputes the
candidate and rejects changed interpretations. It persists the selected candidate
in `BusinessMetadata.authorized_inferred_metrics`, binds metadata to the current
schema fingerprint, and returns the original question for resubmission. A selected
interpretation remains authorized across requests for that schema; it is not a
one-use authorization. Clear its ID in the existing metadata editor to revoke it.

Validated model bindings can persist in `ontology_groundings` for reuse without
another grounding call. Schema changes deactivate these bindings and
authorizations pending revalidation. This workflow does not turn on the existing
global `allow_inferred_metrics` flag, write approved definitions, or claim that
an inferred formula is verified.

Enable the feature in the API process, then restart it:

```powershell
$env:ATLAS_FINANCIAL_ONTOLOGY_ENABLED='true'
.\.venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
```

The configuration template retains `false`; the user's `.env` was not changed.
The existing global inference policy remains available with its previous meaning.

### Original failure and acceptance evidence

Before this change, a revenue question could fail because no exact Revenue measure
or approved definition existed even though an explicit physical sum worked. With
the feature enabled, a compatible transaction-total field can support a proposed
sum as an **INFERRED revenue proxy**. The proposal discloses unresolved gross/net,
tax/refund/recognition, currency and additivity assumptions. Explicit authorization
allows the unchanged business question to proceed through normal planning,
verification and execution. Production code contains no restaurant-specific table
or physical-column names.

The [machine-readable matrix](../artifacts/financial-ontology/validation.json)
records concept, candidate expression/formula, physical operands, semantic status,
authorization, verification, execution and timing for each rehearsal. Planner
responses in these rehearsals are explicit typed fixtures, not live Qwen output.

| Requested test | SQLite, XLSX and CSV rehearsal | Saved live source |
| --- | --- | --- |
| A. Highest `SUM(Order_Total)` by `Restaurant_Location` | Verified physical calculation; correct grouped maximum executed. | Not run: source/model unavailable. |
| B. Which restaurant generated the most revenue? | Previously blocked; now inferred candidate, blocked before authorization, correct grouped maximum executed after scoped authorization. Semantic state remains INFERRED. | Not run: source/model unavailable. |
| C. Average order total by restaurant, descending | Verified physical average; correct grouping and descending order executed. | Not run: source/model unavailable. |
| D. All restaurants' profit | Unsupported without costs, reported profit or an applicable approved definition. No execution. | Not run: source/model unavailable. |
| E. Highest profit margin | Unsupported without the required profit/revenue basis. No execution. | Not run: source/model unavailable. |

All 21 rehearsal checks passed. Independent ontology tests also exercise invoice
totals, sales amounts, gross/net sales, receipts, price/quantity calculations,
opaque model-proposed operands and synthetic profit/cost/expense data. They test
misleading and exact-but-incompatible column names, missing operands, mixed units,
conflicting grains, invalid source bindings/joins, competing revenue bases,
unauthorized inference, revocation and schema changes. Authorized gross/net profit
and net margin execute correctly on synthetic data, including NULL margins for
zero revenue. SQL Server and MySQL inferred rankings compile and pass compiled
query verification; those are not claims of live execution on either server.

Final regressions after code review:

| Check | Result and evidence |
| --- | --- |
| Complete backend, flag disabled | 1,638 passed; [log](../artifacts/financial-accepted-default.txt), [JUnit](../artifacts/financial-accepted-default.xml). |
| Complete backend, flag enabled | 1,638 passed; [log](../artifacts/financial-accepted-enabled.txt), [JUnit](../artifacts/financial-accepted-enabled.xml). |
| Ontology-focused tests | 50 passed; [log](../artifacts/ontology-unit-contradictions.txt). |
| Frontend streaming/rendering tests | 14 passed; [log](../artifacts/financial-release-frontend-tests.txt). |
| Frontend HTTP/SSE/pagination/export/assets tests | 4 passed against a disposable Atlas instance; [log](../artifacts/financial-release-live-frontend-tests.txt). |
| TypeScript and production build | Passed using `npm.cmd run build -- --configLoader runner`; [log](../artifacts/financial-release-build.txt). |

The backend retains an existing Starlette/httpx deprecation warning. The build
retains its large-chunk warning. The default Vite config bundler hit a Windows
sandbox ancestor-directory access error; the existing runner-loader build path
succeeded. No dependency changes were needed.

### Calls and latency

For the revenue rehearsal, the three-backend median wall times were 0.2114 seconds
before the feature (one scripted planning call, no execution), 0.0165 seconds for
the inferred proposal (zero model calls, no execution), and 0.2523 seconds after
authorization (one scripted planning call, execution included). These fixture
timings were measured during regression activity and are not Qwen benchmarks or
comparable successful-query speedups. Unknown opaque operands exercise one
conditional scripted grounding call; persisted validated bindings avoid repeating
that grounding call. Actual Qwen/OmniSQL latency could not be measured because the
configured model service was unreachable.

### Adding packs and known limits

Add a deployment-owned `metadata/ontology/<domain>.v1.json` using the same pack
structure: version, units, semantic operand roles, concepts, aliases, dependencies,
formula templates, aggregation requirements, ambiguity and assumption descriptions.
Template placeholders must exactly match their declared operands. Keep physical
identifiers out of packs; source bindings belong in inspected metadata and approved
dataset-specific definitions. Bump the pack version when its meaning changes, and
run pack-reference, grounding and regression tests. The resolver loads matching
pack files without a domain-specific branch in its core.

Financial v1 is deliberately conservative. Ontology templates bind one inspected
source grain and examine up to 16 operand combinations per template/source. Up to
eight structured model proposals can be retained. New inferred cross-source cost
allocations are unsupported; approved cross-source definitions still use the
existing relationship/cardinality verifier. Unknown currency or grain remains an
assumption, not a verified fact. Currency conversion, accounting-policy selection,
recognition timing and expense completeness are not inferred automatically.
Unfamiliar terminology may require conditional grounding or an owner-authored
definition. Qwen accuracy, real-server acceptance and production latency remain
unverified in this environment. Keep the feature gated until those checks succeed.

### Source file manifest

Created:

- `metadata/ontology.py`
- `metadata/ontology/financial.v1.json`
- `tests/test_financial_ontology.py`
- `scripts/validate_financial_ontology.py`

Modified:

- `.env.example`, `config.py`
- `metadata/business_metadata.py`, `metadata/schema_inspector.py`
- `agent/orchestrator.py`, `agent/reasoning/engine.py`, `agent/reasoning/requirements.py`
- `agent/verification/constraint_registry.py`, `agent/verification/question_constraints.py`, `agent/verification/plan_verifier.py`
- `web_api/server.py`, `web_api/formatters.py`
- `frontend/src/lib/api.ts`, `frontend/src/pages/Chat.tsx`
- `frontend/src/components/ChatMessage.tsx`, `frontend/src/components/MetricDefinitions.tsx`
- `frontend/tests/metric-rendering.test.mjs`
- `README.md`, `docs/ARCHITECTURE_RESTORATION.md`

Generated validation artifacts and the production frontend build are separate
from this source manifest. Documentation was modified only after implementation,
testing, validation and final code review were complete.

## Financial Ontology v1.0.1: live integration correction

This section supersedes the earlier ontology activation and validation status.
The correction is implemented in the normal pipeline. No ZIP was created for this
work. Code defaults still disable the feature; the deployment's existing `.env`
now contains `ATLAS_FINANCIAL_ONTOLOGY_ENABLED=true`, preserving its other settings.
Configuration is loaded from the project directory, with process environment
variables taking precedence. Changes require backend initialization/restart.

### Exact live failure

Actual saved requests 430, 432 and 434 contain the revenue, profit and margin
questions respectively. Each made one real Qwen planning call, returned
`UNRESOLVED`, had empty metric-resolution outcomes, and never entered an ontology
grounding stage. At the start of this work neither the deployment `.env` nor the
running process environment provided the ontology flag, so its imported default
was false. The live worker was using the generic planner/verification path.

`ReasoningEngine.finish` then classified a planner expression as `INFERRED` whenever
its remaining failures were missing business definitions. Structural validity did
not establish financial meaning: even `SUM(Order_Total)` labelled Profit satisfied
that fallback classification. `ChatMessage` displayed this fallback as an
unapproved proposal with a raw expression. It had no ontology candidate ID, so the
authenticated authorization endpoint correctly could not authorize it. The
analytical verifier correctly blocked execution before OmniSQL.

The actual request schema also carries `routing_selected_tables` for the SQL
restaurant source alongside an unrelated spreadsheet. Ontology grounding now
honors that existing routing decision instead of offering the spreadsheet's
price/quantity operands as an alternative restaurant calculation.

### Implemented corrections

- `config.py`: explicit project `.env` loading and diagnostics for the effective
  configuration source; normal process-environment precedence is retained.
- `metadata/ontology.py`: effective flag/pack diagnostics, selected-source scope,
  semantic evidence checks for reported profit/cost/expense roles, distinct operand
  checks, and rejection of conflicting monetary roles. Margin denominators require
  revenue evidence; an unidentified monetary field or another profit field is
  insufficient. Unknown required financial meanings stop without a model call.
- `metadata/ontology/financial.v1.json`: version `1.0.1`, declarative evidence
  requirements, incompatible roles, misleading-name exclusions and actionable
  missing-operand explanations. Physical restaurant identifiers remain absent
  from production ontology logic.
- `metadata/business_metadata.py` and the metadata API: schema fingerprints ignore
  advisory hints and samples, while retaining physical types, units, keys and
  trusted metadata. An advisory refresh cannot silently revoke an unchanged
  interpretation; a real schema change still deactivates it.
- `agent/reasoning/engine.py`: raw planner proposals remain `UNSUPPORTED`, and
  effective ontology state accompanies results. Unrelated questions skip financial
  grounding. Request/outcome logs contain concept IDs, counts, strategy, semantic
  state and authorization state, not credentials or database values.
- Semantic contracts now include a readable `display_formula`. The existing
  verifier logs rejection constraint/reason codes without copying private values.
  Existing semantic checks, IR validation, repairs and SQL certification remain
  mandatory.
- `/api/health`: reports `semantic_features.financial_ontology`, pack versions,
  configuration source and process ID. Startup logs expose the same safe state.
  The authorization endpoint accepts only validated inferred/ambiguous candidates
  from an owned message, recomputed against current schema.
- `ChatMessage`, `Chat` and `MetricDefinitions`: show the business metric, readable
  formula, bound columns, assumptions, semantic state and a valid authorization
  action. JSON is retained only under optional technical details. Unsupported
  proposals have no authorization action. The client handles a newly adopted chat
  ID, prevents duplicate authorization submissions, avoids resuming into a switched
  conversation, and reruns the unchanged question after authorization. Missing or
  disabled backend diagnostics explicitly identify restart/activation problems.

No source tables, credentials, global inference policy, SQL transport settings,
SQL compiler, OmniSQL certification, or execution implementation were replaced.
`agent/orchestrator.py`, `agent/reasoning/requirements.py` and the public formatter
were traced; their existing routing, structured planning and response propagation
remain in use. A proposed global prompt expansion was removed because it consumed
context capacity unnecessarily.

### Before and after

| Question | Live failure before correction | Corrected behavior |
| --- | --- | --- |
| Which restaurant generated the most revenue? | Empty ontology outcomes; unapproved `SUM(Order_Total)` planner proposal; no usable authorization action. | The selected SQL source offers total-amount and price-times-quantity interpretations as competing hypotheses. Selecting the total-amount proxy produces authorized **INFERRED** evidence. The original recorded Qwen plan then verifies and compiles to certified grouped/ranked SQL. Actual execution after the fix remains blocked by the process authentication issue below. |
| Show all restaurants' profit. | Sales totals proposed as Profit; semantic verification blocked execution. | The actual restaurant schema has no cost/expense/profit operands. Return unsupported with the missing reported-profit or revenue-minus-cost/expense evidence; no Qwen, OmniSQL, execution or authorization action. Valid synthetic cost/profit measures execute through the existing IR. |
| Which restaurant has the highest profit margin? | A standalone sales sum labelled Profit; no valid margin calculation. | Require a supported profit numerator and compatible revenue denominator. Missing operands remain unsupported. Supported synthetic margins use a ratio of totals and return NULL for zero revenue. |

### Validation and evidence boundaries

The [real-schema report](../artifacts/financial-live-fix/inspect_live_path.json)
uses the running application's inspected schema and actual recorded Qwen proposal.
It verifies the explicitly selected revenue proxy and certifies generated SQL with
`GROUP BY Restaurant_Location`, descending total revenue and `TOP 1`. It is an
authorization/compilation **dry run**, not a successful live SQL execution. Business
metadata in the production profile was not authorized or rewritten by that test.

The [browser report](../artifacts/financial-live-fix/browser_check.json) and
[enabled screenshot](../artifacts/financial-live-fix/browser-8767.png) show actual
React interactions, authenticated HTTP authorization, unchanged-question resubmission
and verified spreadsheet execution against isolated synthetic data. The expected
maximum is calculated independently. The global inference flag remains false.
Profit/margin stay blocked; disabled mode exposes no authorization action and
hides raw JSON. This uses typed planner fixtures, not live Qwen inference.

New integration cases cover revenue-only data, revenue/cost, reported gross profit,
reported net profit with operating expenses, zero revenue, NULL/missing amounts,
ambiguous gross/net revenue, misleading role bindings, duplicate labels with
distinct restaurant keys, metadata refresh, source routing and runtime diagnostics.
SQLite and spreadsheet results are compared with independent calculations. SQL
Server variants are compiled and AST-certified; their independent data oracle runs
on SQLite. They are not described as live SQL Server executions.

| Final check | Result |
| --- | --- |
| Full backend, flag disabled | [1,665 passed, zero failures](../artifacts/financial-live-fix-final-off.txt); [JUnit](../artifacts/financial-live-fix-final-off.xml). |
| Full backend, flag enabled | [1,665 passed, zero failures](../artifacts/financial-live-fix-final-on.txt); [JUnit](../artifacts/financial-live-fix-final-on.xml). |
| Financial suite after the final denominator guard | [80 passed, zero failures](../artifacts/financial-live-fix-final-focused.txt). Three final adversarial tests were added after the full runs; all affected financial tests were rerun after that guard. |
| Frontend unit/rendering, both flag environments | 16 passed each: [disabled](../artifacts/financial-live-fix-frontend-off.txt), [enabled](../artifacts/financial-live-fix-frontend-on.txt). |
| Existing frontend HTTP/SSE/pagination/export/assets suite | 4 passed per backend mode: [disabled](../artifacts/financial-live-fix-network-off.txt), [enabled](../artifacts/financial-live-fix-network-on.txt). |
| Browser authorization workflow | Passed enabled and disabled modes against isolated synthetic fixtures. |
| TypeScript / production build | [Passed with the existing runner loader](../artifacts/financial-live-fix-build-final.txt). |

Initial regression runs found context overflow from the unnecessary prompt
addition, which was removed, and a timing-sensitive model-deadline test under
92–95% host memory load. Its fixture now isolates the 0.2-second model-operation
deadline from schema preparation, retains the less-than-two-second response
assertion and verifies model/transport cleanup. Production deadline and execution
reserve safeguards were not changed. Existing Starlette/httpx and bundle-size
warnings remain.

### Remaining live blocker and restart

The existing port-8000 desktop worker (PID 8092 during validation) has not loaded
the new initialization. Its old health response lacks the new diagnostic fields.
A separate updated worker reported ontology enabled with pack `finance 1.0.1`, but
could not restore the saved SQL Server connection in the tool execution context:
SQLSTATE `08001`, native error `-2146893042` (`SEC_E_NO_CREDENTIALS`). Direct source
access fails for the same reason. The configured model endpoint is also unavailable
to the tool-launched client; the real Qwen evidence used above is the existing
worker's recorded output. The working desktop worker was preserved rather than
replaced with an unauthenticated process. All disposable validation listeners were
stopped.

Stop and restart the backend from its existing normal desktop terminal, retaining
that Windows authentication context:

```powershell
$env:ATLAS_FINANCIAL_ONTOLOGY_ENABLED='true'
.\.venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
```

Check `/api/health`: `semantic_features.financial_ontology.enabled` must be true and
the pack version must be `1.0.1`. Ask the original revenue question again to create
a current validated candidate, review its assumptions, and authorize that
interpretation. Historical raw proposals cannot be retroactively approved. Live
authorization-to-SQL-execution acceptance and permanent production readiness
remain **unverified** until that desktop-context run succeeds.
