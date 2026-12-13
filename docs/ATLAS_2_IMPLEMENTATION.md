# Atlas AI 2.0 implementation report

This repository now runs a shared analytical-IR pipeline for normal data questions.
Implementation and offline/live validation are described below. The supported
subset is explicit; this report does not claim universal SQL equivalence, broad
business-answer accuracy, or live validation of every connector.

## Implemented workflow

`DataAgent` discovers and ranks sources, preserves deterministic metadata/chat
routing, and coordinates one verified analytical engine. The engine extracts
requirements, builds an operation dependency graph, resolves flagged ambiguity,
performs bounded candidate repair, verifies the plan, compiles it, verifies the
artifact, executes through the existing infrastructure, and verifies results.

States are RECEIVED, SCHEMA_RESOLVED, REQUIREMENTS_EXTRACTED,
AWAITING_CLARIFICATION, PLAN_GENERATED, PLAN_VERIFIED, COMPILATION_COMPLETED,
QUERY_VERIFIED, EXECUTING, RESULT_VERIFIED, COMPLETED and FAILED. Progress events
contain concise operation summaries. The previous orchestrator SQL/Excel retry
loops have been removed. Compatibility proposal methods are not run alongside
the new engine.

### IR, graph and requirements

- Strict Pydantic models forbid extra fields and validate typed source, column,
  literal, boolean, arithmetic, date, aggregate and window expressions.
- Nodes represent sources, filters, projections, aggregations, joins, derived
  calculations, comparisons, output, sorting and limits. IDs, dependencies,
  requirement references, definitions, grain, duplicate/null/missing policies,
  output contracts and source provenance are explicit.
- Topological validation rejects missing dependencies and cycles. Serialization
  is deterministic, with SHA-256 plan fingerprints.
- Common-subexpression reuse merges identical operations within one compatible
  plan. Join aliases remain separate when required. DAG nodes execute once;
  dataframe intermediates are released after their last consumer.
- Graph fragments carry schema, authorization, definitions, capabilities, time
  and configuration context. Incompatible reuse is rejected. Fragment caches
  contain operation metadata, not query results.
- Complete simple grammars cover row counts, record listing, SUM/AVG/MIN/MAX and
  explicit grouping using discovered identifiers. Unmatched trailing clauses
  prevent the fast path from consuming only part of a question.
- Other questions use one combined structured requirements/graph proposal from
  the existing schema model. Requirement IDs are normalized deterministically.
  Clause evidence, output traces and typed IR are checked locally. There is no
  additional intent model or LLM correctness judge.
- CSV/Excel ISO date parsing is an explicit IR operation. It requires a user,
  conversation or verified metadata declaration of `YYYY-MM-DD`; malformed dates
  become NULL with a disclosed limitation. Source dataframe types are checked
  again before execution, preventing numeric sums from becoming string concatenation.
- An explicit grouping expression from a model can be normalized to its output
  alias only when its supplied immediate-input column and requested output
  establish that mapping. Invalid or ambiguous representations still fail.

### Verification and ambiguity

The composable constraint registry checks schema references, type compatibility,
dependencies, requirement coverage, aggregation grain, relationship evidence,
cardinality/fanout, missing records, time windows, business definitions, backend
capabilities and output contracts. Diagnostics have VERIFIED/INVALID/UNRESOLVED
status, constraint/node/requirement identifiers, reasons, evidence and repair
guidance. UNRESOLVED never authorizes execution.

Join keys are checked against complete inspected FK relationships, identical
physical lineage, or explicitly supplied workspace relationship metadata. Unique
keys and grouping establish cardinality. Multiplicative measures are rejected
when joins could inflate sums/counts; safe many-to-one detail counts are retained.
Missing-record requirements require preserving anti/full semantics. SQL and
Pandas joins preserve SQL NULL-key behavior.

Business definitions are checked in the requested order: the current question,
user conversation evidence, user-attested versioned metadata, and physical schema
evidence. Model descriptions/confidence are not verified definitions. Arithmetic
operands, NULL substitution, undefined recent periods and unspecified anomaly
thresholds have additional checks. Strict mode blocks unresolved definitions.
Exploratory assumptions require explicit mode selection and are returned to the
user as assumptions.

Clarification questions are grouped and partial IR/history is saved in SQLite
chat results. Resumption checks ownership, chat scope, identity, expiry and schema
fingerprints, preserves the prior plan where compatible, and revalidates it.

### Adaptive search and budgets

Search starts with one candidate. A verified initial plan compiles immediately.
Failed candidates receive targeted deterministic repairs before model alternatives:
unique identifier casing, inferred output types, explicit grouping grain and
unsupported model nullability claims. Such repairs do not invent operations or
replace missing values. Explicit non-NULL user requirements are not relaxed.

Candidates record fingerprints, parents, failures, repair history, operation-cost
estimates and call cost. Repeated fingerprints are not re-executed. The bounded
priority queue defaults to three active candidates, three reasoning calls and
one SQL fallback proposal. Missing business evidence requests clarification rather
than speculative branching. Malformed model outputs consume the same budget and
receive typed validation diagnostics.

One request budget covers orchestration and reasoning. Ollama read waits use its
remaining time; streaming checks cancellation and closes responses. SQLite has a
native progress-handler interruption test. Pandas checks between operations,
groups and window partitions. See network-driver limits below.

### Compilation, execution and results

SQL is constructed with SQLGlot ASTs. Identifiers are quoted. Literal values are
bound in final rendered placeholder order, including repeated expressions; they
are not concatenated into SQL. Nodes compile to CTEs with WHERE, GROUP BY, ordering,
limits, joins, EXISTS/NOT EXISTS semi/anti semantics, scalar arithmetic, date
operations and supported windows. Filtering an aggregate node's output supplies
HAVING-equivalent semantics.

A capability registry isolates dialect behavior, including dedicated SQLite date
AST rewrites. Unsupported operations fail closed. The existing SQL safety,
question-coverage, semantic and capability guards still apply. Physical metadata
is refreshed at SQL execution, comparing names, types, nullability, keys and
relationships with the verified snapshot.

SQL artifact verification independently recompiles the trusted IR and compares
the supported AST, exact SQL/bind structure, parameters, connection and schema
fingerprints. This is compiler-artifact integrity checking, not arbitrary SQL
equivalence. Dataframe artifacts likewise must exactly match the verified graph.
No model-generated Python is executed.

Pandas supports filtering, projection, grouping, standard aggregates, arithmetic,
equijoins, semi/anti joins, sorting, limits, dates, missing records, derived
metrics and a tested window subset. It uses the same IR and verification path.

Results are checked for envelope/execution status, required fields, known types,
NULL policy, row-count bounds, grouping uniqueness and nonnegative COUNT
invariants. Empty results retain column metadata. Provenance, assumptions and
truncation limitations are returned. Successful execution alone does not mark an
analysis logically correct. Errors expose types/references rather than credentials.

## Supported dialect scope

| Backend | Implementation / validation |
| --- | --- |
| MySQL | Existing connector and SQLAlchemy driver preserved; AST/safety tests; CTE/window version guards retained; no live server execution in this task |
| SQL Server | Existing SQLAlchemy/pyodbc integration preserved; AST/safety/metadata tests; no live server execution in this task |
| SQLite | Existing read-only connector; real synthetic execution, schema-change rejection and native budget interruption tested |
| Excel/CSV | Existing loaders; real temporary XLSX/CSV files and Pandas execution tested; SQL/Pandas result parity tested |
| PostgreSQL, DuckDB | Existing connectors retained; compiler render/safety tests; no live database validation in this task |
| MariaDB, Oracle | Existing connectors retained and adapters declared; no new live validation; do not interpret this as comprehensive new support |
| Other engines | Registry extension points only; no claim of connectivity, discovery, execution or tested compatibility |

Recursive CTEs, lateral joins, JSON functions and specialized aggregates are not
enabled by the new IR/compiler. Backend capability declarations are distinct from
compiler operation coverage. MySQL FULL OUTER JOIN is rejected. SQL Server
DATETRUNC needs inspected version 16+. Existing engine/driver choices and optional
driver installation behavior remain.

## Caching and instrumentation

Per-workspace bounded caches hold verified plans, graph fragments and compilation
artifacts. Keys cover schema/source identity, authorization, definitions/version,
capabilities, time/timezone, mode/configuration and compiler/model version. Relative
date plans are not reused. SQL metadata caching is connection-object scoped;
schema-advisory cache keys include authorization context. User-attested definitions
are versioned per owner in SQLite. Result rows are never cached.

Metrics include reasoning/SQL call counts, model seconds, tokens when reported by
Ollama, planning, verification, compilation, execution and total seconds, cache
hits, fragments reused, candidates, branches, wire normalization and repairs.
Candidate/constraint audits remain in private local history; the frontend shows
concise verification status, sources, assumptions and useful performance totals.

## Baseline and verification results

The original full suite could not collect because `test_intent_experiment.py`
imported an already-missing module. Its tests were migrated to validate the
explicitly requested removal and integrated IR contract; no failing tests were
disabled or deleted. A separate usable baseline was **183 passed, 3 failed** in
4.27 seconds. Its three failures were SQL Server metadata assumptions, an
incomplete planner test double, and the missing value-routing diagnostic helper.
The recursive no-entity value-routing path was also corrected.

Final backend command:

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/final-delivery-tmp --tb=short
```

The final result is **254 passed, 1 warning in 11.14 seconds**. The final log is
`artifacts/final-delivery-tests.txt`. Coverage includes existing
regressions plus synthetic aggregations, grains, joins/fanout, missing records,
derivations, dates/windows, unknown schemas/columns, ambiguity, strict/exploratory
behavior, invalid model output, backtracking, repairs, call budgets, cache/schema
invalidation, live schema changes, query failures, SQL/Pandas parity, file loaders,
authentication, ownership, SSE history and restart clarification recovery.

Frontend command:

```powershell
cd frontend
npm.cmd run build -- --configLoader runner
```

TypeScript and Vite production build passed: 2,377 modules transformed, 7.99-second
Vite build. Its existing bundle-size warning remains (about 799 KB JS, 230 KB
gzip). One Starlette/httpx deprecation warning remains in backend tests. No browser
visual/E2E automation or live MySQL/SQL Server run is claimed.

## Measured performance

The live baseline uses the retained `QueryPlanner.generate_sql_plan` plus the
existing SQL executor on a newly created synthetic SQLite database. It is not a
reconstruction of historical full-service latency. Models were the configured
`omnisql-fast` (existing OmniSQL variant) and `qwen2.5-coder:7b`.

| Synthetic case | Legacy live SQL path | New path |
| --- | --- | --- |
| Explicit row count | 81.9076 s; 1 SQL call; 2,660 prompt / 32 completion tokens | Zero model calls; later deterministic sample 0.0730 s |
| Explicit grouped sum | 25.8009 s; 1 SQL call; 2,667 prompt / 39 completion tokens | Zero model calls after complete grouped grammar; later sample 0.0686 s |
| Grouped sum outside deterministic wording | No directly identical wording baseline | 107.6508 s; 1 reasoning call; 0 SQL calls; 1,099 prompt / 420 completion tokens; 1 deterministic grain repair; correct result |

These are local samples, with loading and system contention effects. They do not
establish general speedup. The broader IR proposal is substantially more expensive
than legacy SQL generation on this hardware; deterministic coverage and cache
reuse are the practical optimization. Earlier runs exhausted 120/180-second
budgets or returned malformed grouping, and are retained in the artifact logs.
Those failures returned no unverified data.

The offline benchmark runs ten iterations per deterministic question, reports cold
and repeat timings/cache hits, and executes each query again rather than caching
rows. The final row-count sample measured 0.0267 seconds cold and a 0.0122-second
ten-run median; the grouped sum measured 0.0191 seconds cold and a 0.0149-second
median. Repeats showed two plan/compilation cache hits per request, while querying
the source again. Its measured fault corpus rejected **6/6 invalid plans**, falsely rejected
**0/7 supported valid plans**, and compiled **7/7 supported valid plans**. This
small fixture corpus is not broad logical-answer accuracy or universal compiler
coverage. Inspect `artifacts/offline-benchmark.json` for the latest exact timings.

Reproduction commands from the project root:

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_atlas.py --iterations 10
.\.venv\Scripts\python.exe scripts/benchmark_atlas.py --live --output artifacts/reproduced-live.json
$env:ATLAS_ANALYSIS_TIMEOUT_SECONDS = "180"
.\.venv\Scripts\python.exe scripts/benchmark_atlas.py --live --only-new --reasoning-case --output artifacts/reproduced-reasoning.json
```

Primary measurement artifacts: `baseline-tests.txt`, `live-benchmark.json`,
`final-deterministic-comparison.json`, `live-reasoning-verified.json`,
`model-runtime-probe.json` and `offline-benchmark.json` under `artifacts`.
Benchmark data/proposals are synthetic. Tests and benchmarks isolate query audits
from normal user history. The successful broader reasoning measurement used the
180-second configured budget and completed in 107.65 seconds.

## Limitations and unsupported behavior

1. Verification proves supported schema/IR/compiler/output properties. Requirement
   clause tracing cannot prove every interpretation inside arbitrary natural
   language or establish unknown business truth. User-attested metadata is not a
   mathematical proof of a business definition. Unit meanings and backend text
   collations/timezones are not universally inferred or normalized; the parity
   fixtures use unambiguous strings and naive ISO dates.
2. Cross-SQL-connection federation and SQL/spreadsheet joins are rejected. Multiple
   spreadsheet sources need explicit verified relationships and appropriate keys
   or aggregation grain; names alone are insufficient evidence.
3. Pandas joins are equijoins. Distinct windows, multi-column Pandas rank and
   unverified row-window tie ordering are rejected. Unsupported forecasting,
   statistical methods and specialized functions are not silently approximated.
4. Date differences use calendar-day boundaries only. Undeclared week-numbering
   conventions, SQLite date truncation and SQLite clamped month/quarter/year
   addition are rejected. CSV/Excel supports explicitly declared ISO date parsing
   with invalid values disclosed as NULL. SQL text-date parsing and other text
   formats remain unsupported; formats are never guessed.
5. OmniSQL fallback is bounded, but arbitrary unsupported fallback SQL cannot be
   certified by the current compiler-artifact strategy and does not execute. The
   fallback is therefore a proposal interface, not a universal rescue compiler.
6. SQLite has tested native interruption. Network MySQL/SQL Server driver calls
   have cooperative checks before/after execution; hard interruption of an
   already-blocking remote driver call is not implemented or claimed. Individual
   native Pandas operations likewise finish before their next checkpoint.
7. Strict verification is intentionally conservative when keys, relationships,
   input grain, types or definitions are unknown. Unknown output types are
   unresolved; no universal SQL/type/function compatibility is claimed.
8. Live reasoning succeeded for one measured broader question. Earlier failures
   and the 107-second successful call show that local inference remains a material
   limitation. No comprehensive live NL accuracy benchmark or remote-database
   equivalence/performance benchmark was completed.
9. The workspace initially had no Git repository. No Git checkpoints were
   created. Baseline, regression and measurement artifacts provide the available
   engineering record. Existing user data and the historical intent benchmark
   CSV were not deleted.

## File manifest

Created:

- `agent/reasoning/`: `__init__.py`, `analytical_ir.py`, `requirements.py`,
  `ambiguity_resolver.py`, `graph_builder.py`, `tot_controller.py`, `plan_state.py`,
  `engine.py`.
- `agent/verification/`: `__init__.py`, `constraint_registry.py`,
  `plan_verifier.py`, `compiled_query_verifier.py`, `result_verifier.py`.
- `agent/compilation/`: `__init__.py`, `dialect_registry.py`,
  `operator_registry.py`, `sql_compiler.py`, `excel_compiler.py`.
- `agent/runtime/`: `__init__.py`, `reasoning_cache.py`, `execution_budget.py`.
- `metadata/business_metadata.py`, `scripts/benchmark_atlas.py`, `.env.example`.
- `tests/conftest.py`, `tests/test_atlas_v2.py`, `tests/test_atlas_v2_api.py`.
- This report, `docs/ATLAS_2_MIGRATION.md`, and measurement/regression artifacts.

Modified:

- `agent/orchestrator.py`, `agent/planner.py`, `agent/llm_provider.py`,
  `agent/schema_understanding.py`, `agent/value_routing.py`, `config.py`.
- `connectors/sql_connector.py`, `connectors/sqlalchemy_connector.py`,
  `metadata/schema_inspector.py`, `execution/sql_executor.py`.
- `web_api/server.py`, `web_api/formatters.py`.
- `frontend/src/lib/api.ts`, `frontend/src/pages/Chat.tsx`,
  `frontend/src/components/ChatMessage.tsx`.
- `tests/test_intent_experiment.py`, `README.md`; generated frontend build output
  and TypeScript build cache were refreshed.

Removed: `scripts/benchmark_intent_models.py`, `INTENT_MODEL_EXPERIMENT.md`.
No dependency was added, no user data was deleted, and no failing test was disabled.

## Start Atlas

From the project root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn web_api.server:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```powershell
cd frontend
npm.cmd run dev -- --configLoader runner
```

Open `http://127.0.0.1:5173`. The existing `start_website.bat` is retained as an
alternative launcher. Keep the existing `.env` and locally installed Ollama
models; `.env.example` is a template for new installations, not a replacement for
existing secrets or saved connections.
