# Architectural reliability repair — 1 November 2026

Implemented in the existing typed analytical pipeline. No dependencies, API
payloads, connector interfaces, business definitions or source routing rules
were added. Existing test files were preserved.

## Root causes and production evidence

The engine imported `requirements.py`, a separate copy of the extractor.
The newer `requirements.py` had column-wire normalization that never reached
that execution path. Compact proposals, canonical proposals and controller
alternatives also received different construction steps.

The recorded failure is present in private trace request
`3a3ff4e3-3864-4427-b653-ca0253c60409`. The graph contains a source `s0`, a filter
`n1`, then aggregate `n2`. Its `group_by` and `grain` are both
`[s0, Region, Salesperson]`, but only `Region`, `Salesperson` and the aggregated
`Total Sales` are projected. Its output contract declares those three fields.
The extra dependency ID has no corresponding projected expression or physical
column. The metric also references the ancestor source instead of its immediate
filtered input. These are graph wiring errors, not missing business dimensions.

Existing repair could forward the metric through the filter, but grouping-token
cleanup recognized only the aggregate's immediate input ID. It missed `s0`
behind `n1`; model repair repeated that same invalid grouping. Independent alias
repair paths could also add the physical grouping column before recognizing its
existing renamed projection, creating an ungrouped duplicate projection.

The old verifier rejected unknown grouping outputs and filtered keys containing
missing fields, but could still derive a key from other malformed aggregations
(duplicate groups, aggregate-valued groups or invalid operands). Grouping
validation and key production are now one operation: an invalid aggregation
cannot supply a certified grouping key.

Context allocation reserved as little as zero output tokens, then called any
positive residual capacity a fit. It understated actual minimum capacity and
shortfall. Conversely, explicit compact-stage requests always allocated the
entire reasoning context floor even when a smaller context sufficed.

## Execution path and implementation

The existing schema discovery/routing in the engine supplies inspected metadata
to deterministic planning or `RequirementExtractor`. The extractor selects
relevant physical schema, attaches server-owned clauses, requests a proposal,
expands compact/patch syntax and parses the typed `AnalyticalPlan`. Both canonical
and compact proposals now pass through `materialize_columns`. Verification,
bounded deterministic/model repair, final verification, SQL/DataFrame compilation,
compiled-artifact verification, execution and result verification remain in place.

- `agent/reasoning/requirements.py` is a compatibility import of the canonical
  extractor, including the existing private cache/legacy-planner imports. The
  engine imports the canonical module directly.
- `agent/reasoning/grouping.py` binds output aliases and physical/qualified
  references using actual input shapes and exact passthrough lineage. It
  materializes only explicitly demanded, uniquely bound grouping columns.
  Renamed/composite groups, node grains and downstream contract grains share
  this resolution. Multiple eligible projections/lineages remain unresolved;
  transformed expressions are not equated with their operands.
- `agent/reasoning/planning_wire.py` materializes upstream groups before
  downstream joins consume them, propagates qualified field demands, and uses
  the shared binder instead of independently adding physical group projections.
  Untagged canonical output types still go through the existing deterministic
  provenance repair, preserving established verification and repair telemetry.
- `agent/reasoning/schema_repairs.py` recognizes redundant dependency tokens
  throughout verified ancestry. It removes a token only when all explicit
  projected dimensions remain and no reachable physical field has that name.
  Source-catalog aliases are supported, and frozen patch operations are respected.
- `agent/reasoning/tot_controller.py` uses the shared grouping repair. Model
  candidates must retain original requirement text, kind, clause associations
  and output associations, pass deterministic verification, and improve the
  failure set without introducing a new violation. Syntax alone cannot pass.
- `agent/reasoning/graph_builder.py` supplies a proposal-equivalence fingerprint
  that ignores node/field renames while retaining executable computations,
  sources and relational semantics. It is used only to stop repeated repair,
  never as execution authorization. Duplicate aliases no longer establish
  a single passthrough identity.
- `agent/verification/grouping.py` owns grouping validation and exact-column key
  propagation. Complete composite keys are preserved through renames, with a
  bounded representative choice that prefers aliases in the declared grain.
  `plan_verifier.py` delegates those responsibilities while keeping expression,
  relationship, cardinality, capability, question, definition and contract checks.
- `agent/reasoning/requirements.py` supplies failed-node expressions, input
  fields, declared grain, certified keys, lineage and consumers to repair, in
  addition to existing invariant diagnostics and relevant schema selection.
- `agent/llm_provider.py` reserves at least `min(requested_output, 512)` tokens.
  Requests below that minimum report the real required total and shortfall;
  they do not silently lower the minimum. Explicit stage allowances use rounded
  demand sizing bounded by configured capacity; default reasoning requests
  retain their model-specific context floor. Input estimation, 50% input
  headroom and 128 safety tokens remain explicit. Transport/deadline/call budgets
  and truncation detection remain active.
- `pytest.ini` selects the active `tests/` directory and a workspace-local temp
  directory. Archived test copies and result logs are not executable tests.
- `tests/test_graph_reliability.py` adds 38 synthetic regression cases.

## Regression coverage

The new cases cover single and multiple dimensions, composite keys, qualified
and renamed fields, missing grouping projections, absent metrics that cannot be
invented, downstream grain aliases, multiple rename stages, transformed values,
unknown fields, ambiguous aliases and distinct source lineages, duplicate groups,
aggregate-valued groups, missing operands and inconsistent grain. They also cover
canonical/compact initial-and-repair consistency, legacy import compatibility,
equivalent model failures, requirement removal, SQL Server/MySQL compilation,
SQL/Excel result parity, frozen patch operations, ancestor tokens after a filter,
real-column collisions and context minimum boundaries/invalid capacities.

The exact original question also executes end to end over synthetic spreadsheet
data with two independently varying dimensions and renamed output fields. The
provider is scripted, and the result totals are asserted independently.

## Baseline and final evidence

The shell has no `python` command; commands used `.venv/Scripts/python.exe`.
No Git repository exists here. A recoverable source checkpoint of 206 files was
created before edits at `artifacts/reliability-source-checkpoint.zip`, with SHA-256
manifest `artifacts/reliability-checkpoint-manifest.json`.

The initial full discovery run stopped with four collection errors: a UTF-16
`test_results.txt` collected as a doctest, and three import mismatches caused by
archived test copies in `artifacts/system-planning-original/tests`.
See `artifacts/reliability-baseline.txt`. The explicit active-suite baseline,
using a writable temp directory, was **1,090 passed, 3 failed, 0 skipped** in
90.78 seconds; see `artifacts/reliability-baseline-runnable.txt`.

All three baseline failures were repaired:

- `test_compact_stage_budgets_are_separate_and_fit_context`
- `test_context_allocation_reserves_headroom_without_allocating_full_ceiling`
- `test_capacity_exception_has_actual_budgets`

The final full run passed **1,131 tests, 0 failed, 0 skipped**, with one existing
deprecation warning, in 82.09 seconds. All 38 new cases passed. Evidence is in
`artifacts/reliability-final.txt` and `artifacts/reliability-final.xml`.
Intermediate focused runs are retained in
`artifacts/reliability-step*.txt`; the last broad affected run passed 230 cases,
and the ancestor-focused run passed 63 cases.

`artifacts/reliability-production-replay.json` records the actual failed graph
replayed against its captured schema. One deterministic repair resolves all four
original violations, retaining both dimensions. DataFrame compilation, artifact
verification, read-only execution against the matching local workbook and result
verification passed: **30 rows**, with `Region`, `Salesperson`, `Total Sales`,
and **zero model calls**. This is replay of recorded model output, not a fresh
generation claim. Result values are not duplicated in this report.

## Limits

Live SQL Server/MySQL connections and a fresh Ollama generation were not run.
SQL adapter compilation and synthetic SQL/Excel execution are covered. Frontend
tests/build were not rerun because no frontend/API interface changed. The
existing Starlette/httpx deprecation warning remains. Token estimates are still
estimates; provider token metrics and truncated-output safeguards remain necessary.
Ambiguous physical bindings and unknown business definitions intentionally remain
blocked. The verifier remains a combination of extracted reusable checks and
the existing constraint registry; this repair does not rewrite every verifier
subsystem or claim general natural-language correctness.
