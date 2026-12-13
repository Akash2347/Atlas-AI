# Analytical coverage and execution-budget fixes

See [architecture restoration](ARCHITECTURE_RESTORATION.md) for subsequent changes:
exploratory-only policy, no default overall deadline, primary OmniSQL generation
and disk-backed pagination/export. Measurements below describe the earlier revision.

Implemented and checked on 26 October 2026. The workspace was not a Git checkout,
so Git checkpoints and a Git diff were unavailable. Existing application data,
credentials, `.env`, local models and dependencies were retained.

## Root causes

1. Requirement extraction and coverage verification treated evidence wording as
   provenance. A legitimate paraphrase could fail the substring comparison before
   analytical verification. Model-generated requirement names also needed to be
   normalized without changing their associations or graph references.
2. The previous deterministic grammar did not recognize either reported record
   question. Both therefore required Qwen, even when the physical schema made a
   complete deterministic plan possible. Generic database counts also needed an
   explicit ambiguity check rather than an arbitrary table choice.
3. Qwen inference dominated the request: the supplied diagnostic measured
   96.864 seconds, including 13.474 seconds loading and 64.637 seconds generating
   tokens. Verbose context, an unnecessarily large starting context allocation,
   and the reasoning call's model-lifecycle policy added avoidable work.
4. Budget ownership and transport cancellation were incomplete. A deadline needed
   to include workspace queuing and schema/source work, interrupt the wait for
   model output, reserve downstream time, and prevent an unaffordable full retry.
   Some backend failures also appeared as normal answers instead of terminal SSE
   errors with actionable diagnostics.
5. Inspection found a separate metadata edge case: unavailable SQL Server unique
   key inspection is represented by `None`, which some consumers iterated as a
   list. Filtered unique indexes also cannot establish whole-table uniqueness.

## Implemented behavior

### Clause associations and compatibility

The IR accepts versions 2.0 and 2.1. New proposals use 2.1 and carry typed original
`question_clauses` and per-requirement `source_clause_ids`. Clause identifiers are
deterministic hashes in a distinct `clause_` namespace; repeated clauses receive
separate occurrence identities. The conservative decomposition splits unquoted
semicolons and newlines, preserving quoted separators and ordinary conjunctions.

Extraction provides the model with the original IDs/text, checks all associations,
and returns structured diagnostics for unknown IDs, missing associations, altered
clause context and uncovered clauses. Evidence may paraphrase the request.
Many-to-many clause/requirement associations are supported. Normalizing requirement
IDs updates node, expression, contract and definition references without changing
clause IDs. Invalid requirement references still fail the existing verifier.

Associations establish provenance, not proof of natural-language understanding.
All existing schema, expression/type, dependency, relationship/cardinality, grain,
missing-record, time, definition, capability and output checks remain. Definition
evidence is still subject to its existing stricter rules. Invalid plans cannot
reach compilation/execution merely by listing valid clause IDs.

An association failure provides the previous typed proposal plus diagnostics for
a targeted repair, subject to remaining time and call limits. Repairs undergo
full verification. Exhaustion returns the missing clause's original text and a
terminal error; it does not invent requirements. Genuine unresolved definitions
continue through clarification and resume.

Saved 2.0 plans remain readable. Legacy provenance migrates only when recoverable:
a single clause has one possible association; multiple clauses require original
evidence that identifies them. Unsafe cached plans are invalidated. Cache/compiler
version keys changed, and pending clarification proposals are rechecked against
the resumed question, current schema and definitions before use.

### Adaptive planning and schema context

A declarative record-operation grammar builds typed IR through discovered source
aliases, columns and verified keys. The existing complete aggregation/grouping
grammar remains. Unsupported syntax and contextual follow-ups use structured
reasoning rather than dropping constraints. No production table, column, business
entity or question-to-SQL fixture was introduced.

- A count of database records is deterministic only when its scope resolves to
  one actual table. Multiple tables cause clarification, including related tables;
  the planner does not assume that their counts should be added.
- Explicit first/last limits are retained. First/last requires a verified unique
  ordering, or clarification. An available declared key can supply a stable order,
  with a result disclosure that it does not establish chronology. Explicit user
  ordering and direction are preserved.
- A listing without a requested limit has no IR limit. The existing delivery row
  cap remains a disclosed transport safeguard.
- Filename/sheet aliases and CamelCase/underscore identifiers are derived from
  metadata. Filtered or nullable unique indexes cannot prove stable uniqueness.

Both deterministic and model plans enter the same GoT/ToT, verification,
compilation, compiled-artifact verification, execution and result-verification
path. The orchestrator passes its planning decision forward rather than running
two independent planners. Complex questions still use Qwen and bounded ToT.

Model context removes advisory prose and sample values, retains physical types,
keys, relationships and verified definitions, and narrows only confidently named
sources with their complete verified relationship components. Uncertain or broad
source requests retain broader context. The prompt retains a concise graph syntax
guide: a shorter schema-only trial was rejected because it produced an invalid
graph, so that trial was not retained as the final prompt.

`AnalyticalPlan.model_json_schema()` is forwarded intact to Ollama's `format`
argument. Temperature remains zero. Starting context is based on the request,
with room for the existing 3,000-token output capacity and growth to configured
capacity. Oversized context and truncated output are explicit terminal failures;
input and partially generated plans are not silently truncated into success.

### Deadlines, cancellation and model lifecycle

The API creates one absolute monotonic deadline before workspace queuing. The
same budget reaches source discovery, planning, verification, compilation and
execution. Stage timings are measurements, not additional charges to the deadline.
Workspace/model admission waits check cancellation and remaining time.

The installed Ollama SDK uses an owned asynchronous client inside the existing
request worker. Deadline/cancellation polling interrupts first-byte and token
waits, cancels and awaits the owned read, and closes response/client transports
before releasing model admission. No detached inference thread is started.
Cleanup has bounded close waits. The application does not kill the shared Ollama
server or unload a model used by another request.

Reasoning keeps the existing Qwen model resident briefly instead of applying the
schema-description unload policy. Schema Explorer's separate configuration is
preserved. Ollama retains control of CPU/GPU placement; no forced GPU allocation
was added. Process-local model concurrency defaults to one for this hardware.

The model deadline reserves downstream verification/execution time. A further
proposal requires both that reserve and the greater of the repair minimum or the
last observed model-call duration. A slow invalid response therefore cannot
trigger a retry that is already unlikely to fit. Local deterministic repairs
remain cheap and fully verified.

SSE now reports typed terminal errors, cancellation and a deadline independently
of worker completion. Heartbeats maintain stream activity. React settles its
loading state and retains structured diagnostics; its reader closes immediately
on a terminal event even if the connection remains open. No private model thoughts or
pending plan internals are exposed.

### Caching and instrumentation

Existing schema, plan, compilation, clarification and graph-fragment caches remain
scoped by schema, permissions, business definitions, capabilities, time and
configuration. Relative-time plans retain their existing invalidation behavior;
results are not cached. SQL execution refreshes physical metadata. Dataframe
execution also rechecks types and complete-frame uniqueness/nullability of keys
used as evidence, invalidating analytical caches if those assumptions change.

`atlas.performance` records request IDs and independent stages:
`schema_discovery`, `source_routing`, `question_decomposition`,
`deterministic_planning`, `model_loading`, `model_prompt_evaluation`,
`model_token_generation`, `analytical_verification`, `candidate_repair`,
`sql_compilation`, `sql_execution`, and `result_serialization`. Dataframe,
compiled-query/result verification, workspace/model queue and structured-planning
stages are also recorded where applicable. Model metrics include available token
counts, Ollama component durations, total duration, call counts, cache hits,
repairs and remaining time. Ollama durations in the structured model metric are
nanoseconds; stage durations are seconds. Nested timings overlap and must not be
added to infer request wall time. Serialization is logged at the API boundary
after analytical performance has been attached to the result.

Performance logs contain metrics and metadata identifiers, not prompts, model
output, connection strings or row values. Existing query-audit storage retains its
separate established behavior.

## Configuration

The request timeout remains **120 seconds**. Existing `.env` values were not
changed. New defaults, documented in `.env.example`, are:

| Setting | Default | Purpose |
| --- | ---: | --- |
| `ATLAS_EXECUTION_RESERVE_SECONDS` | 10 | Preserve downstream time |
| `ATLAS_MIN_REPAIR_SECONDS` | 15 | Minimum admission estimate for another proposal |
| `ATLAS_MIN_MODEL_SECONDS` | 5 | Minimum admission estimate for the initial model call |
| `ATLAS_REASONING_NUM_CTX` | 4096 | Starting reasoning context |
| `OLLAMA_REASONING_KEEP_ALIVE` | Existing `OLLAMA_KEEP_ALIVE` (normally `2m`) | Brief reasoning model residency |
| `ATLAS_MODEL_CONCURRENCY` | 1 | Bound simultaneous model work per process |

The existing `OLLAMA_NUM_CTX` permits context growth above the starting reasoning
size. If required input plus configured output exceeds available context, Atlas
reports `MODEL_CONTEXT_CAPACITY`; select a narrower source scope or configure
capacity appropriate for the machine. Model-call limits remain three reasoning
calls and at most one SQL fallback call.

## Measurements

These are actual observations, not universal latency guarantees.

| Observation | Before | After |
| --- | --- | --- |
| Reported first-ten-record question, deterministic eligibility | Prior grammar returned no plan | Verified deterministic plan, zero model calls |
| Reported database count, one table | Prior grammar returned no plan | Verified deterministic count, zero model calls |
| Database count, multiple tables | Scope could require model interpretation | Clarification, zero model calls and no query |
| Backend regression suite | 254 passed in 14.70 s | 298 passed in 20.06 s |

The new disposable SQLite benchmark executes each reported question ten times
through `DataAgent`, with independently calculated expected rows. The first-ten
case's median was **0.01920 s** (cold **0.04457 s**); the count's median was
**0.01299 s** (cold **0.01288 s**). Both matched expected results, used zero model
calls and reported two warm plan/compilation cache hits. Adding an unrelated
table produced clarification. These local fixture timings exclude HTTP/browser
overhead and do not represent live MySQL/SQL Server latency. See
[`planning-fix-benchmark.json`](../artifacts/planning-fix-benchmark.json).

The supplied original Qwen log measured **96.864 s**, 1,596 prompt tokens and 287
generated tokens. A live final-prompt synthetic grouped-sum run measured:

- **47.4877 s** total analytical pipeline; **47.438 s** model wall time.
- **799 prompt tokens**, **180 completion tokens**, one reasoning call, zero SQL
  generation calls and zero model ToT branches.
- Loading **7.4600 s**, prompt evaluation **9.1009 s**, generation **30.6035 s**.
- One deterministic output-type repair, followed by full verification; correct
  grouped results of 10 and 8, with 72.5 seconds remaining.

See [`fix-live-verified-shape.json`](../artifacts/fix-live-verified-shape.json).
The original diagnostic and this run are different requests and warm/load states,
so they are not a controlled paired speedup. An earlier same-synthetic-question
artifact measured 107.65 seconds, also under different prompt/load conditions.
The over-compressed prompt trial took 62.975 seconds and failed verification; its
unaffordable retry was correctly refused. That failed trial remains recorded in
[`fix-live-reasoning.json`](../artifacts/fix-live-reasoning.json).

## Tests and reproducible commands

Baseline: **254 passed**, one existing Starlette/httpx deprecation warning.
Final: **298 passed**, the same warning; no tests removed or disabled. The 44
additional backend cases cover paraphrase/exact evidence, many-to-many provenance,
missing/unknown clause IDs, requirement-reference remapping, invalid graphs,
targeted repair, legacy migration, deadline accounting, slow/failed/cancelled
models, concurrent/queued work, canonical schema forwarding, context/output
limits, schema/cache invalidation, ambiguous scopes, stable ordering, explicit
limits and Pandas execution. Existing join, fanout, aggregation, date, safety,
authentication, API compatibility, MySQL/SQL Server compilation and Excel/CSV
tests also pass. Evidence: [`fix-final-tests.txt`](../artifacts/fix-final-tests.txt).

Frontend: **6 stream tests passed**; TypeScript and the Vite production build
passed. The build retains the existing large-chunk warning. Stream tests use
Node's native TypeScript stripping (Node 24 tested), without added dependencies.
The final stream suite took 216.73 ms; Vite built 2,377 modules in 6.25 seconds.
Evidence: [`fix-frontend-stream-tests.txt`](../artifacts/fix-frontend-stream-tests.txt)
and [`fix-frontend-build.txt`](../artifacts/fix-frontend-build.txt).
No visual browser end-to-end run was performed.

From the project root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp
.\.venv\Scripts\python.exe scripts/benchmark_planning_fixes.py
.\.venv\Scripts\python.exe scripts/benchmark_atlas.py --live --only-new --reasoning-case --output artifacts/live-recheck.json
```

The last command invokes real local Ollama and may take appreciable time.

```powershell
cd frontend
npm.cmd run test:stream
npm.cmd run build -- --configLoader runner
```

## Exact source-file manifest

Created:

```text
agent/reasoning/clause_coverage.py
agent/reasoning/deterministic_planner.py
agent/reasoning/planning_context.py
tests/test_clause_and_runtime_fixes.py
frontend/tests/streaming.test.mjs
scripts/benchmark_planning_fixes.py
docs/PLANNING_RELIABILITY_FIX.md
```

Modified:

```text
config.py
.env.example
agent/llm_provider.py
agent/orchestrator.py
agent/source_ranker.py
agent/reasoning/analytical_ir.py
agent/reasoning/requirements.py
agent/reasoning/engine.py
agent/reasoning/tot_controller.py
agent/runtime/execution_budget.py
agent/verification/constraint_registry.py
agent/verification/plan_verifier.py
agent/compilation/excel_compiler.py
execution/sql_executor.py
connectors/sqlalchemy_connector.py
metadata/schema_inspector.py
metadata/business_metadata.py
web_api/server.py
web_api/formatters.py
frontend/src/lib/api.ts
frontend/src/pages/Chat.tsx
frontend/src/components/ChatMessage.tsx
frontend/package.json
tests/test_atlas_v2.py
tests/test_atlas_v2_api.py
README.md
docs/ATLAS_2_MIGRATION.md
```

The existing mock-model fixtures were updated to emit explicit clause provenance;
their analytical assertions remain. Frontend build output and local compiler/test
caches were regenerated. Measurement artifacts were added under `artifacts/`.
No source files were removed, no ZIP was created, and no dependency was added.

## Remaining limits

Legitimate budget exhaustion remains possible. Qwen on partial CPU offload is
still expensive, and these changes do not make all questions deterministic. A
clause association does not prove every business interpretation: material
unknowns still require clarification. Unsupported compiler operations remain
subject to existing capability errors and fallback-equivalence restrictions.

Existing MySQL and SQL Server connectors, dialect compilation and tests remain;
no live MySQL/SQL Server server was exercised in this fix. Excel/CSV execution and
SQLite SQL/Pandas comparisons are covered by automated tests.

Real Ollama transport waits are interruptible and owned tasks/streams are cleaned
up. Model residency after cancellation is intentional keep-alive, not a detached
application generation task. Arbitrary injected synchronous clients only have
cooperative cancellation. Network database driver calls and an individual Pandas
operation retain their existing driver/cooperative interruption limits; the SSE
deadline still terminates the frontend and blocks subsequent unverified work.
Model admission is process-local; running several API worker processes multiplies
that concurrency, so the default single-worker launcher is appropriate here.

Start the API with:

```powershell
.\.venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
```

Start the frontend in a second terminal with `cd frontend` followed by
`npm.cmd run dev -- --configLoader runner`. The existing `start_website.bat`
launcher remains available.

## Deterministic semantic resolution and conditional Qwen

The existing `metric_resolution_evidence` implementation remains the single
expression parser and evidence binder. It inspects approved definitions, explicit
user formulas, source-authored computations/descriptions and physical measures
before the structured planner is invoked. Numeric types, units, inspected operand
identity and verified relationship dependencies remain mandatory. A proposed
output name is not evidence that its business meaning is correct.

`SemanticMetricResolution` in `agent/verification/constraint_registry.py` describes
the result using the existing typed IR expression and source-reference models:

| Internal outcome | Meaning | Execution authority |
| --- | --- | --- |
| `RESOLVED_VERIFIED` | Independently bound evidence establishes the metric | Semantic authorization; the whole plan and SQL must still verify |
| `RESOLVED_INFERRED` | An explicitly configured inferred definition binds | Requires `allow_inferred_metrics=true`, plus full verification |
| `AMBIGUOUS` | Conflicting expressions remain for the same metric and source scope | None |
| `UNSUPPORTED` | Binding/evidence is insufficient | None |

Contracts retain the requested metric, source scope, typed candidate expression,
physical bindings, evidence, assumptions and `execution_authorized`. The existing
public result states remain `VERIFIED`, `INFERRED` and `UNSUPPORTED`. A disabled
inferred definition may appear as a candidate with authorization false; it never
enters executable metric evidence. Structural verification does not upgrade
inferred business meaning. Ambiguous definitions are not resolved by picking the
first expression.

The planner receives source-scoped metric equations and a compact policy summary.
Ordinary verified physical measures already carry their binding evidence and do
not need duplicate contract payloads. This keeps the existing constrained-context
repair path working without removing required columns or increasing token limits.

There is no separate semantic model endpoint or extra semantic model call.
The existing configured Qwen structured-planning proposal supplies any missing
candidate expression. Its typed wire parser, source binding and full graph
verification validate that proposal; model assertions are never approved facts.
An analytical planning call can still be necessary even when metric semantics
resolve deterministically. Direct deterministic query rules continue to avoid
Qwen where they already apply.

The existing bounded repair controller performs deterministic repair first. Unique
case/separator variants of an already-produced output can be projected into the
requested contract, preserving lineage and grouping. Ambiguous names are not
guessed. Repairable structural failures may consume a conditional Qwen retry;
pure missing semantic evidence terminates without another attempt to justify the
same interpretation. Candidate fingerprints, progress checks and the existing
model/repair budgets remain unchanged. `Diagnostic.repair_kind` adds actionable
binding, lineage, grain, output, relationship, dialect and semantic-evidence labels
without replacing the existing diagnostic categories.

Reusing an enriched schema cannot preserve revoked authority. Resolution annotations
are recomputed, and source-derived definitions added for planning are tagged and
removed before rebinding. Revoking inference permission or removing a source
definition therefore cannot leave behind an executable cached proof. Existing
source/schema/policy fingerprints, request isolation and registered-definition
schema invalidation remain in effect.

### Configuration, registration and diagnostics

The existing authenticated `/api/analytical-metadata` endpoints and Schema explorer
metadata editor manage the registry. `definitions` contains approved business
definitions. `inferred_definitions` contains explicitly nominated assumptions;
these require `allow_inferred_metrics=true`. Load the current document, preserve
its relationships/keys, edit the intended definitions and validate/save through
the backend. A schema-fingerprint mismatch requires revalidation. No model
proposal is automatically persisted or promoted. Legacy metadata remains
compatible. The planning value `exploratory` is not inference authorization.

Responses include request-scoped semantic outcomes and the schema/policy fingerprint
under `analysis_audit.semantic_resolution`. Proposed expressions include physical
provenance, structural validity and bounded verification diagnostics. The existing
candidate records, SQL proposal audit, query history and execution metrics distinguish
analytical IR, IR-compiled SQL, OmniSQL proposals, verified SQL and execution.
An IR-only failure does not claim that SQL was generated or executed.

Private proposal/candidate files remain opt-in with `ATLAS_DEBUG_ERRORS=1`.
`ATLAS_DIAGNOSTIC_MAX_FILES` defaults to 256 per existing diagnostic directory;
new files stop being written when that directory reaches the limit. Existing
files are not deleted. `ATLAS_DIAGNOSTIC_MAX_BYTES` defaults to 2097152 per
proposal/candidate snapshot; oversized writes are skipped. Returned request audit
data remains available. Storage limits or write errors do not change analytical
answers. These traces can contain user-question literals and schema names and
must remain private; no connection credentials are added.

### Validation and measured limits

The pre-change suite passed 1,382 tests. After implementation, all **1,395 tests
passed**, with one existing Starlette warning, in 100.45 seconds. Thirteen new
generic regressions cover typed authority, conflicting definitions, missing
operands, output-identity repair, conditional structural retry, request-scoped
diagnostics, storage limits, schema changes and revoked evidence. The complete
suite retains SQL Server/MySQL compilation, SQLite execution, Excel/CSV, alias,
grouping, ranking/window, unit, NULL, policy, concurrency and isolation coverage.
Ten frontend rendering/streaming tests, TypeScript checking and a production
Vite build using `--configLoader native` also passed. No frontend source or
planning-wire bare-string validation was changed in this implementation.

Request `a041fa24-a261-4b7b-8349-f0139adf07c9` is preserved in
`artifacts/deterministic-semantic/request.json` with its original proposals.
It used two reasoning calls, four candidate records, three repair attempts and
37.19 seconds total, with no SQL compilation/execution. Its graph produced
`Restaurant_Location` while the contract required `Restaurant Location`.
Offline re-verification now repairs that alias without the second model call;
the unsupported revenue interpretation still fails correctly. This is an
offline replay, not a measured production latency improvement.

Real synthetic SQLite execution through the engine returns independently checked
values of 16/3, 3 and NULL for a registered ratio. Approved and explicitly
authorized inferred policies execute with their distinct public states; strict
policy does not execute the unapproved interpretation. The injected planning
provider uses one call per case. Exact responses and compiled dialect artifacts
are in `artifacts/deterministic-semantic/independent-execution.json`.

Fresh production validation attempts could not establish an encrypted SQL Server
session: ODBC 18 reports SChannel `SEC_E_NO_CREDENTIALS` (`08001`, `-2146893042`),
despite TCP connectivity. Configured model access fails from this process with
WinError 10013. Neither TLS nor the configured model was substituted. Accordingly,
the four original business questions and direct-column production controls could
not be freshly replayed or numerically validated here. Historical source records
and synthetic values are not current production evidence. Missing cost information
or unapproved revenue/profit meaning remains unsupported; no accounting formula
or source mapping was invented.

The verified source backup is now located at
`C:\Users\Akash\Documents\Atlas_Source_Backup_20261104_203700_035402.zip`
(808,507 bytes). Its integrity was rechecked and SHA-256 remains
`d65500eebd4a2d16e8b76aa5dfeed691e7f22bc5153ceab46e961582bf653b73`.
The implementation comparison against that archive is recorded in
`artifacts/deterministic-semantic/changes.diff`. This documentation section was
updated after code review, the final full test run, frontend checks and live
connectivity attempts for that repair. The subsequent composition extension is
documented below.

## Source-independent metric composition

The existing deterministic resolver now composes declared metrics recursively.
It remains the only evidence binder; no second resolver, model, dependency or
business-formula dictionary was added. An approved equation such as a ratio of
two named measures expands into the measures' actual expression trees and source
bindings before analytical planning. A metric output never needs a physical
column with the same name.

Dependency identifiers normalize case, separators and identifier formatting.
Spelling similarity and singular/plural guesses do not establish synonyms.
Synonyms require source-authored column `aliases` metadata or an explicit
registered alias equation. Unqualified references that collide with both a
physical field and a different metric definition are ambiguous, rather than
silently selecting either interpretation. A qualified source-column reference
selects the physical field. Source-authored computed SQL retains its physical
operand interpretation.

Expansion records component definition IDs and assumptions, detects cycles and
conflicting definitions, and is bounded to 16 dependency levels, 512 visited
expression nodes and 16,384 characters per equation. Missing operands remain
unsupported. A composed approved wrapper does not upgrade an inferred component:
the result remains INFERRED, requires the existing explicit authorization, and
discloses the component's equation. Revoking permission invalidates execution
even when an enriched schema was previously resolved successfully.

### Supported expression structures and verification

The existing expression parser now handles recursive row and aggregate
expressions, ratios/percentages, weighted expressions defined by trusted
equations, distinct counts of inspected text or numeric fields, and searched
`CASE WHEN` conditional aggregates. Comparisons, boolean predicates, NULL tests
and numeric negation use the existing finite operator vocabulary. Parsing is
limited to a single scalar expression: query-level clauses, extra statements and
unsupported functions are rejected. This is not arbitrary SQL execution.

`case_when` is an explicit three-argument conditional IR expression: predicate,
true value and false value. The verifier checks a boolean predicate and compatible
branch types/units. NULL predicates take the false branch, matching SQL. Explicit
literal branches retain the declared equation's semantics. SQL compilation emits
CASE with predicate context preserved for SQL Server; Pandas evaluates through
Series selection, without eval or executable model code. COUNT DISTINCT accepts
inspected nonnumeric operands without relaxing arithmetic type checks.

Source metadata may declare `allowed_aggregations`, including `count_distinct`.
The resolver and verifier enforce those restrictions on physical measures;
numeric type alone cannot override an inspected non-additivity restriction.
Metadata compaction and spreadsheet inspection preserve both that property and
trusted aliases. Existing schemas without these optional properties keep their
previous behavior.

Arithmetic over aggregates is staged into an aggregate producer and a downstream
derive operation. Exact aggregate components are reused at the same grouping
grain. Row-level expressions stay inside their aggregates; SUM(a*b) is not
replaced by SUM(a)*SUM(b). The verifier recognizes exact evidence-backed aggregate
subexpressions under intermediate aliases while retaining full expression,
immediate-input, grain, relationship and fanout checks.

Deterministic repair can reconstruct a supported composed metric that the model
incorrectly referenced as a physical column, then introduce the required
aggregate/derive stages. It does not silently replace an explicit user request
to aggregate that metric again. Nested aggregate formulas without the necessary
separate-grain operations remain unsupported rather than being flattened.

Window, conditional, ranking and count outputs cannot establish unrelated
business meanings through their names. Specifically named, singly bound metric
requirements also need an evidence-backed value when the output uses a generic
alias. Existing generic row-count aliases, explicit arithmetic and calendar
comparison behavior remain compatible. Semantic approval and structural SQL
verification remain separate.

### Planning, inference and ambiguity workflow

Resolved contracts include dependencies, physical operands, evidence, state and
execution authorization. The configured Qwen planner receives these through the
existing source-scoped structured-planning path. Its existing proposal is reused;
there is no extra semantic-model endpoint or automatic approval call. Unsupported
semantic evidence, conflicting interpretations and denied inference do not cause
repeated model guesses. Independent structural failures still receive bounded
deterministic or model-assisted repair and full re-verification.

`definitions`, `inferred_definitions` and `allow_inferred_metrics` retain their
existing meaning. Inferred definitions now work for loaded Excel/CSV sources as
well as SQL. They require explicit per-definition configuration and the existing
permission flag; planning mode never enables that flag. The metadata API validates
composition, persists evidence in the existing store and rejects circular
definitions. Inferred components are never copied into approved definitions.

The public semantic result additionally distinguishes AMBIGUOUS from UNSUPPORTED.
The existing verification result remains UNRESOLVED for both. The chat shows
alternatives, equations, missing evidence and unauthorized proposals with source
lineage. Neither ambiguous nor unsupported results show an empty success table.
The existing Schema explorer metadata editor is the explicit place to select,
register or authorize a definition; there is no automatic frontend approval or
interactive continuation of analytical requests. The editor remains an advanced
JSON interface, not a formula-building wizard.

### Changed implementation and tests

The production files changed by this extension are:

- `agent/verification/question_constraints.py`, `constraint_registry.py` and
  `plan_verifier.py`: recursive binding, dependency contracts, ambiguity,
  inference provenance and semantic/type/grain enforcement.
- `agent/reasoning/analytical_ir.py`, `planning_wire.py`, `requirements.py`,
  `graph_builder.py`, `schema_repairs.py`, `tot_controller.py` and `engine.py`:
  conditional IR, metadata context, aggregate staging, composed-alias repair,
  failure-specific retries and public semantic states.
- `agent/compilation/operator_registry.py`, `sql_compiler.py` and
  `excel_compiler.py`: the finite conditional operator and its SQL/Pandas behavior.
- `metadata/schema_inspector.py` and `web_api/server.py`: preserve inspected
  semantics and validate source-independent inferred definitions.
- `frontend/src/lib/api.ts` and `frontend/src/components/ChatMessage.tsx`:
  ambiguity, unauthorized definitions and untrusted proposal presentation.

`tests/test_universal_semantics.py` adds 193 parameterized cases across unrelated
laboratory and logistics schemas, each exercised through SQLite, XLSX and CSV
where appropriate. They include weighted compositions, percentages, distinct
text counts, conditional aggregates, running totals, registered synonyms,
recursive row expressions, cycle/budget failures, name collisions, units,
non-additivity, source relationships, independent preaggregation, authorization
revocation, generic output aliases and malformed physical references. New
frontend rendering cases cover ambiguity and unauthorized proposals. Existing
test expectations were not weakened; the intentional public AMBIGUOUS addition
is covered by the updated client and new tests.

The baseline was **1,395 passed**. The final complete backend suite passed
**1,588 tests**, with zero failures and one existing Starlette warning, in
109.10 seconds (`artifacts/universal-semantics/reviewed.txt`). All **13 frontend
rendering/streaming tests**, TypeScript checking and the production frontend build
passed; Vite used its native configuration loader and retained its existing
large-chunk warning. SQL Server and MySQL compilation tests passed, together with
the existing temporal, ranking, join, API, question-isolation and table-value
regressions. The planning-wire rejection of ambiguous bare strings remains intact.

Thirty execution records are retained in
`artifacts/universal-semantics/execution-evidence.json`: 24 resolver/compiler/file
execution cases and six complete engine cases. Planning responses in the latter
are injected; schema/file loading, transformations, repairs, compilation,
verification and SQLite/Pandas execution are real. Recorded plans were reverified
against the final code. Fixtures independently establish grouped weighted results
of 5, 10 and NULL; conditional totals of 8, 10 and 0; distinct counts of 2, 1 and 0;
percentages of 25, 100 and NULL; and cumulative values of 5, 15 and 15. Separate
verified-source composition tests yield 2, 3 and 0.5 and reject the same join when
its relationship evidence is removed. These are synthetic values, not restaurant
results. Resolver execution cases use no model; engine cases use the existing
single injected planning call and deterministic repair. No live Qwen speedup is
claimed from those timings.

### Production limits and remaining boundaries

Fresh encrypted SQL Server inspection still fails with ODBC 18/SChannel
`SEC_E_NO_CREDENTIALS`, and the configured model endpoint is inaccessible from
this process with WinError 10013. The four restaurant questions therefore were
not freshly executed or independently validated. Their status is recorded in
`artifacts/universal-semantics/production-replay-status.json`; current schemas,
compiled production queries and financial results are intentionally absent.
Historical schemas are not used as current production proof. Neither encryption,
certificate validation nor the configured model was weakened or substituted.

This implements source-independent evidence-based composition, not unconditional
understanding of every unfamiliar business term. Missing accounting definitions,
missing operands, unknown conversion rates, unverified relationships and implicit
aggregation/time grains still prevent execution. Currency calculations require
trusted definitions and available compatible rate/unit evidence; rates are not
invented or fetched automatically. Multi-stage/time/window structures use the
existing typed IR and verified grain operations; arbitrary SQL functions or raw
window SQL inside registry equations are not newly supported. Cross-connection
federation remains subject to the existing execution engine's capabilities.
Existing numeric representations and conservative schema-fingerprint invalidation
remain unchanged; no new arbitrary-precision or universal natural-language
equivalence guarantee is made.

The original source backup in Documents retains its verified integrity and
SHA-256 above. Final validation is summarized in
`artifacts/universal-semantics/final-validation.json`. This section was updated
only after implementation, full regression testing, frontend checks, execution
evidence review, backup verification and live connectivity attempts were complete.
