# Quantitative semantics and transactional repair

This change repairs demonstrated construction and repair defects and adds typed
quantitative/calendar evidence to the existing IR 2.1 pipeline. **Live acceptance
is incomplete:** this process cannot reach Ollama, and the configured SQL Server
session fails during ODBC security setup. No universal natural-language or live
performance guarantee is claimed.

## Root causes established from artifacts

The pre-edit investigation is in [quantitative-investigation.md](quantitative-investigation.md).

* Ranking request `a75a2b9b-e49f-4902-9730-bb42e7d3d96a`: both complete recorded
  candidates explicitly declared a lowercase grouping alias while the immediate
  input exposed the differently capitalized physical column. Compact expansion
  only projected exact names. Metric-case repair did not restore the grouping
  projection. Unknown grouping, grain and missing output diagnostics followed
  from this construction defect; the value of the requested limit was unrelated.
* Comparison request `141910de-4ae6-40b9-9e1b-d22b84ef8dc1`: both candidates used
  naked columns as join/filter predicates and computed the reference mean at the
  same grouping as the entity mean. The actual captured question is the shorter
  rating-only comparison, **not** the full rating-plus-revenue question. Captured
  metadata has no separate city binding, verified entity key or relationship.
  Creating a city key or declaring two same-grain means equivalent would invent
  evidence. The captured repair retained source context; cross-request state
  contamination and source/relationship loss were not established in this case.
* The compact predicate grammar admitted scalar expressions. Type checking caught
  them late; the model could repeat the same representational defect in repair.
* Repair telemetry counted changed deterministic proposals as repairs, but model
  alternatives only as branches. Early exceptions could bypass metric copying.
  Two planning calls could therefore report zero repair attempts.
* Repair candidates were not uniformly isolated from their parents, checked for
  new violations before advancing, or persisted when rejected. Repeated graph
  structures could consume the remaining budget without useful progress.
* Numeric/temporal interpretation was split across row selection, predicate
  regexes, model text and separate clock reads. Grouped/scientific numerals could
  be partially interpreted; relative-date verification did not consistently prove
  the requested boundaries. The same request could use different clock instants.

Earlier `binary.sum`/`binary.avg`, context-capacity and contract investigations
remain in the existing reasoning, performance and output-contract reports. This
change retains those fixes and does not attribute the newer failures to them.

## Architecture and verified scope

* Unique case/separator normalization binds only existing immediate-input field
  identities. Explicit grouping aliases materialize their physical projection and
  grain. Ambiguous spellings remain invalid. Output-contract and complete graph
  verification still run; no missing grouping is guessed from a sample question.
* Compact predicate grammar now constrains comparisons/logical expressions and
  boolean literals. Legacy responses still pass through independent type checks.
  Arithmetic cannot serve as a boolean predicate.
* A shared quantity/calendar evidence layer preserves exact Decimal spelling,
  source spans, semantic roles and normalized intervals. Limits, thresholds,
  ranges, identifiers (including leading zeroes), precision, percentages,
  population percentages, ordinals and offsets remain distinct. These lexical
  facts constrain the existing semantic planner; they do not select metrics,
  sources, joins or question-specific plans.
* One aware reference timestamp belongs to each request budget. Planning,
  verification, calendar lowering and relative-cache decisions use it. Absolute
  ISO dates/ranges, explicit years, named months with years, calendar periods,
  rolling months/years, elapsed sub-day windows, relative days and year-to-date
  have reusable normalization. Month arithmetic clamps actual month lengths;
  elapsed windows use UTC instants across DST. A nonexistent local calendar
  boundary fails explicitly. Fiscal years require verified start month and year
  labelling metadata. Calendar weeks require a week-start convention.
* Source DATE precision and timestamp precision remain distinct. Inclusive date
  ends become next-day exclusive boundaries. Explicit timestamp restrictions
  cannot be fabricated from DATE labels. Coverage proves both boundaries on the
  same column identity and respects AND/OR semantics.
* Canonical operators now include round, remainder, elapsed seconds, full clock
  extraction and explicitly named statistical variants. Typed temporal literals
  are ISO-validated, numeric literals must be finite, and backend capabilities
  govern compilation. SQL and dataframe execution share explicit time/percentage
  conversions. A source numeric type alone does not establish a percent scale.
  Sample/population variance and deviation are distinct; unsupported statistics
  and dialect capabilities fail before execution.
* Periodic selection must use an actual global row-number expression and a
  guaranteed ordinal predicate; modulo over a numeric identifier is insufficient.
  Population percentages require a guaranteed fraction filter over row number and
  a complete count of the same population; unrelated rank/arithmetic nodes are
  insufficient. Numeric ranges
  must constrain one verified value identity.
* Group-relative mean checks require discovered/verified group identity, a
  separate reference grain and a comparison that actually consumes that mean.
  Missing group evidence has a schema-resolution diagnostic and does not become
  a request for users to define an internal operator.
* Diagnostics add expression, expected/observed evidence and deterministic-repair
  eligibility. Existing targeted repair includes immediate schemas, invariant
  failures and the frozen contract. Proposals run on copies and undergo full
  verification. Only verified plans execute. Progressing intermediate candidates
  must remove failures without introducing new ones. Repeated/error-equivalent
  candidates and new violations are rejected and recorded under the existing
  bounded budgets. Changed grouping/projection metadata is recomputed.
* Metrics distinguish initial planning, deterministic attempts/candidates,
  model-assisted attempts, successful/progressing/rejected repairs and final
  verification failures. The legacy repair count now includes model repair calls,
  including repeated or failed responses.

No endpoint, credentials, TLS settings, context limits, timeout, attempt budget,
model routing, frontend contract or source activation policy was changed. No new
model or dependency was added. Existing memory, source discovery, SQLGlot safety,
SQL Server and dataframe paths remain in place.

## Files changed for this request

| File | Change |
| --- | --- |
| `agent/runtime/execution_budget.py` | Request reference instant and repair counters. |
| `agent/reasoning/analytical_ir.py` | Additive typed temporal literals, units, time dtype and literal validation. |
| `agent/reasoning/schema_repairs.py` | Unique canonical physical-column spelling resolver. |
| `agent/reasoning/planning_wire.py` | Immediate-input binding, explicit grouping projections and predicate grammar. |
| `agent/reasoning/quantitative_semantics.py` | New shared quantity evidence and calendar normalization. |
| `agent/reasoning/requirements.py` | Supply compact typed evidence and preserve unit/calendar metadata. |
| `agent/reasoning/question_operations.py` | Distinguish percentage selection from row limits. |
| `agent/reasoning/calendar_comparison.py` | Use the request reference clock. |
| `agent/reasoning/tot_controller.py` | Transactional candidates, verification progress, convergence and telemetry. |
| `agent/reasoning/engine.py` | Isolated relative-time cache behavior, counters and schema-evidence failure reporting. |
| `agent/verification/constraint_registry.py` | Add structured diagnostic evidence fields. |
| `agent/verification/plan_verifier.py` | Numeric, temporal, statistical and unit typing; integrate quantitative coverage. |
| `agent/verification/question_constraints.py` | Exact grouped/scientific comparisons, scoped predicate witnesses and shared clock. |
| `agent/verification/quantitative_verifier.py` | New independent quantitative, temporal and group-reference coverage. |
| `agent/verification/result_verifier.py` | Validate time-valued results. |
| `agent/compilation/operator_registry.py` | Canonical operator signatures, statistical vocabulary and unit conversions. |
| `agent/compilation/dialect_registry.py` | Capability-gated temporal/statistical lowering and typed SQL literals. |
| `agent/compilation/sql_compiler.py` | AST compilation for typed literals, new operators and explicit unit conversion. |
| `agent/compilation/excel_compiler.py` | Corresponding dataframe execution and SQL-consistent rounding/remainder. |
| `tests/test_quantitative_architecture.py` | Varied construction, quantity, temporal, typing, execution and repair regressions. |
| `tests/test_quantitative_live_matrix.py` | Independent live-harness oracle and comparison checks. |
| `tests/test_architecture_restoration.py` | Replace obsolete unsupported-number expectations with exact-number checks. |
| `tests/test_calendar_comparison.py` | Freeze the new request-owned clock alongside the existing calendar test clock. |
| `scripts/replay_quantitative_candidates.py` | Reconstruct exact recorded source addresses and replay both incidents. |
| `scripts/validate_quantitative_matrix.py` | Ten fresh-model cases with discovered disposable schema and independent oracles. |
| `docs/quantitative-investigation.md` | Root-cause record written before application edits. |
| `docs/quantitative-repair-report.md` | This evidence report. |

Previously added Ollama transport/ODBC diagnostics and service-validation scripts
were reused, not replaced. Artifacts and private model traces are not application
configuration; do not publish their schema/question contents.

## Verification and measured performance

The final full Python suite passed **975 tests**, with **0 failures, 0 errors,
0 skips** and one existing Starlette/httpx deprecation warning, in **779.26 s**.
This includes all **79 new checks** (75 quantitative architecture cases and
4 live-harness checks) and 896 existing cases. Evidence:
`artifacts/quantitative-release.txt` and `artifacts/quantitative-release.xml`.
The new checks cover SQLite execution, dataframe execution, dialect compilation,
sample/population statistical oracles, DST/leap dates, threshold/range typing,
percentage scales, grouping aliases and repair rejection. The frontend streaming
suite passed all 6 tests without changes.

An earlier complete run had 969 passes and two failures. The strict date-literal
comparison regression was fixed by source-precision normalization and equivalent
DATE-boundary proofs, with three new parameterized checks. The one-second deadline
test reached admission control before inference under 94–95% RAM load; it passed
unchanged in isolation and in the final complete run. Its assertions and timeout
were not relaxed. Interrupted intermediate reruns are not counted as successful
full-suite evidence. Host load and test startup varied considerably; suite runtimes
are not inference benchmarks.

`artifacts/quantitative-baseline.txt` records six failing structural regressions
before the fixes. `artifacts/quantitative-recorded-replay.json` contains both
saved responses for each incident, their reconstructed IR and exact diagnostics.
Both ranking responses now verify and compile to independently validated T-SQL.
Both comparison responses are correctly rejected. This is **recorded response
replay**, with zero new model calls and no production execution, not live success.

| Measurement | Observed result |
| --- | --- |
| Prior failing request | User reported approximately 34 seconds, 2 Qwen calls, no SQL execution. |
| Recorded ranking initial candidate replay | Construction 0.0353 s; verification 0.1705 s; 0 new model calls; T-SQL artifact verified; not executed. |
| Recorded ranking repair candidate replay | Construction 0.0075 s; verification 0.0080 s; 0 new model calls; T-SQL artifact verified; not executed. |
| Recorded comparison replay | Initial/patch verification 0.0139/0.0218 s; both invalid; no compilation or execution. |
| Fresh Qwen transport attempt | 1 attempt, 1.094 s transport wall time; no received chunks or inference token counts. |
| Qwen context | Estimated 1,379 input tokens; 3,072 output allowance; effective context 6,144, configured ceiling 16,384. |
| Fresh OmniSQL transport attempt | 1 attempt, 0.937 s transport wall time; no received chunks or inference token counts. |
| OmniSQL context | Estimated 745 input tokens; 1,000 output allowance; context 4,096. |
| Live database execution | Not reached; connection setup failed before a query. |
| Live ten-case matrix | 10 blocked at discovery preflight; 0 per-case model calls; semantic correctness not evaluated. |

Transport failure times are **not inference speed measurements**. Replay
construction/verification timings are in the JSON artifact and cannot be compared
with prior live inference as a speedup. No matched before/after hardware/model
benchmark was possible. No planning-latency, repair-success-rate or live semantic
correctness improvement is claimed without those measurements.

## Fresh live results and rerun commands

`artifacts/quantitative-services-live.json` records a fresh check using the saved
source/model configuration. Ollama discovery fails with socket permission denial
`WinError 10013`; Qwen and OmniSQL transport attempts fail before receiving output.
The ngrok bypass header is present. SQL TCP succeeds; ODBC Driver 18 is installed,
but `08001` includes “Encryption not supported on the client” and “No credentials
are available in the security package (-2146893042)”. Windows integrated auth,
encryption and the previously configured trust setting were retained.

`artifacts/quantitative-live-matrix.json` lists the threshold, year, rolling-month,
date-range, percentage-growth, ranking, grouped, comparative, mixed temporal and
multi-table cases, discovered synthetic metadata and independent reference rows.
All ten are blocked, not skipped as successes. Fixture/oracle checks pass with
varied generated names; `--prepare-only` is explicitly not model execution.

Run from the normal Windows terminal that has service/security access:

```powershell
.\.venv\Scripts\python.exe scripts\validate_configured_services.py --request-id a75a2b9b-e49f-4902-9730-bb42e7d3d96a --output artifacts\quantitative-services-terminal.json
.\.venv\Scripts\python.exe scripts\validate_quantitative_matrix.py --output artifacts\quantitative-matrix-terminal.json
```

The matrix uses the configured models and a disposable discovered SQLite source;
it does not replace the configured production SQL Server test. Its successful
execution would establish synthetic-model behavior, not production-data accuracy.

## Remaining limitations

* Fresh model-generated plans, production SQL execution and the complete ten-case
  semantic acceptance matrix remain unverified because of the service/session
  blockers. The implementation must not be called a proven permanent universal
  fix until those checks succeed.
* Typed lexical coverage recognizes documented constructions, not arbitrary
  English equivalence. Unresolved quantities can have executable witnesses without
  a complete proof of their semantic role. It is a guard alongside the semantic
  model, definitions, requirement coverage and deterministic graph verification.
* Comparison/YoY/MoM policies continue to use existing multi-population temporal
  verification. This change does not prove every possible growth formulation or
  infer business calendars, recurrence scopes, weights or percent scales.
* Fiscal quarters/months, free-form fiscal-calendar prose, underspecified named
  dates, calendar weeks and ambiguous calendar/DST policies need additional verified
  interpretation. Structured fiscal-year metadata is supported; a missing
  definition is not guessed.
* Group-reference identity matching is conservative. Arbitrary semantic synonyms
  and all functionally equivalent foreign/composite-key group representations are
  not independently established by the added lexical guard. Native dialect
  execution for new statistics/time operations still needs live backend checks.
* The added population-percentage proof supports an explicitly normalized
  `row_number / full_population_count <= fraction` with a verified unique order.
  Other percentile/tie policies and algebraically equivalent formulations need
  their own semantic proof; unrelated arithmetic cannot serve as coverage.
* DATE labels cannot recover lost clock precision. Named-zone source storage
  conventions, arbitrary dimensional algebra and every dialect's DST conversion
  require explicit metadata/capabilities rather than assuming equivalent behavior.
* Existing source activation remains MSSQL/Excel. Legacy MySQL and CSV behavior
  remains covered by compatibility tests; this task does not reactivate disabled
  source types or expand unsupported cross-source execution.

Internal defects still fail safely after bounded evidence-driven repair when a
verified interpretation cannot be established. Verification was not suppressed,
and no result was fabricated to satisfy the example questions.
