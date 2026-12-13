# Shared planning pipeline investigation and repair

## Status

Basic retrieval, filtering, scalar aggregation, grouping, and an explicitly staged comparative aggregation have passed fresh end-to-end execution. The uploaded workbook also passes retrieval and aggregation against independent calculations. This is **not a claim that every analytical question is fixed**: one natural-language comparative question still produces an invalid model graph, and the saved SQL Server connection cannot complete its ODBC/TLS handshake in this environment.

Configured models remain `qwen2.5-coder:7b` and `omnisql-fast`. No model, endpoint, credential, timeout, or database-security setting was changed.

## History and architectural investigation

`git status` and `git log` both report that this workspace is not a Git repository; there is no `.git` directory or known working commit. Earlier development snapshots exist under `artifacts/architecture-original`, but their successful operation cannot be established from their presence alone. They were compared with the incident-time source captured under `artifacts/system-planning-original`.

The comparison is saved in [system-planning-history-comparison.patch](../artifacts/system-planning-history-comparison.patch). The exact repair diff and hashes are in [system-planning-changes.patch](../artifacts/system-planning-changes.patch) and [system-planning-change-manifest.json](../artifacts/system-planning-change-manifest.json). New diagnostic and regression files are additional to that snapshot diff.

| Stage inspected | Finding |
| --- | --- |
| Decomposition: `clause_coverage.decompose_question` | Server-owned clause identities remain intact. No decomposition replacement was needed. |
| Extraction: `RequirementExtractor.propose`, `_parse_proposal` | A retained real request labels “last 10 records” as `time`. Requirement names and clause references use separate namespaces; existing normalization/remapping was retained. |
| Semantics: quantitative, temporal, question-operation modules | Row selections and temporal intervals already have separate evidence extractors. Their distinction was not consistently applied to model requirement labels and executable witnesses. |
| Source routing: `DataAgent._ask`, `source_ranker`, `planning_context` | Existing coverage-based routing and verified relationship paths were preserved. Successful traces bind to the expected inspected source. No arbitrary source preference was added. |
| Compact planning and IR construction | Confirmed literal metadata loss, a codec/grammar mismatch, and dependency tokens being treated as grouping aliases. Compact planning remains in use. |
| Graph verification and coverage | A blanket temporal-predicate invariant rejected valid date sorting/grouping/calculation. Independent boundary, schema, lineage, grain, and relationship checks remain mandatory. |
| Bounded repair: `ToTController.search`, schema repairs | Existing revalidation and strict failure-set improvement were retained. Ordinary grouping missed a correction that ranking-specific code could perform. |
| SQL handoff | Verified SQL compilation, configured SQL-model proposals, AST certification, execution, and result verification succeed on basic fresh SQL cases. No separate SQL planning path was introduced. |
| State and caches | Cache entries are deep-copied and schema-fingerprinted; unrelated conversational history is excluded. No cross-request contamination was reproduced. The engine cache revision was advanced for the corrected contracts. |

There is insufficient evidence to attribute these defects to a particular commit or establish a production-wide failure percentage. Existing diagnostic directories contain synthetic tests as well as real requests and cannot serve as a production denominator.

## Confirmed causes and earliest failing stages

1. **Requirement extraction and verification disagree about time.** The retained request `3f5688c4-deea-4d7e-890b-057feee8b39c` asks for ten records, receives a `time` requirement, then fails with “Time requirement has no typed date predicate.” Independently constructed, correctly ordered date plans fail the same invariant. The retained model graph also omits ordering; simply suppressing its temporal failure would permit an incorrect last-N selection. Current verification independently rejects that unordered limit.
2. **Compact encoding destroys valid literal metadata.** `compact_expression` converts numeric literals to JSON scalars even when they carry duration or percentage units. The first loss occurs in encoding, before canonical verification. All five tested unit-bearing literal forms lose metadata before the correction and retain it afterward.
3. **The generation grammar rejects a representation its codec emits.** `compact_node` can emit `{expression, requirements}` for per-expression associations, but the constrained generation schema accepted only a bare compact expression at that location. The grammar now uses the existing shared `BoundExpression` definition.
4. **Ordinary grouping cannot recover a redundant dependency token.** Fresh real model output for “Sum value by band from Samples” declares `group_by: ["s1", "band"]`. `s1` is the source node, not a field or output alias. The old generic construction leaves this invalid; existing node-token cleanup is gated by ranking-entity detection. Model repair repeats the defect. Shared normalization now removes only non-field dependency tokens when all explicitly projected grouping dimensions remain. Actual fields with the same spelling are protected.
5. **MySQL and CSV were explicitly disabled outside the planner.** Configuration, API input validation, file loading, and the frontend intentionally limited sources to SQL Server and Excel. Existing tests required those restrictions. These source paths were restored to satisfy the current preservation requirement.
6. **Explicit source aliases and scalar aggregation destroy bindings needed by a later comparison.** The staged live proposal declares a source alias `n0` but reads its discovered `s1` address, then attaches a filter to a global average while reading the group total that aggregation removed. Compact construction now receives the original authoritative source-address map and binds only a unique identical immediate source. The existing scalar-broadcast repair now reconnects a scalar aggregate's own declared input population when its missing fields are explicitly referenced alongside the scalar result. A grouped, non-scalar reference remains invalid. No metric or relationship is inferred.

Evidence: [historical request trace](../artifacts/system-planning-historical-trace.json), [literal/grammar reproduction](../artifacts/system-planning-codec-evidence.json), [direct matrix before](../artifacts/system-planning-matrix-before.json), and [fresh grouping failure](../artifacts/system-planning-live-synthetic.json).

## Corrections and responsible functions

| Files/functions | Correction |
| --- | --- |
| `agent/reasoning/requirements.py`: `normalize_requirement_semantics`, `_parse_proposal` | Reclassify explicit row-selection labels without creating temporal intervals; retain temporal wording and interval evidence. |
| `agent/reasoning/question_operations.py`: `SelectionFact`, `selection_facts`, `verify_question_operations` | Preserve first/last selection intent and reject last-N execution without ordering. |
| `agent/verification/requirement_coverage.py`: `witnesses`; `plan_verifier.py`: `coverage` | Recognize typed temporal ordering, grouping, calculations, explicit parsing, and projection. Exact requested boundaries still require the independent temporal/quantitative proofs. |
| `agent/reasoning/planning_wire.py`: `compact_expression`, `_proposal_schema`, `materialize_columns` | Retain literal metadata, expose shared per-expression bindings, uniquely bind explicit source aliases, and normalize grouping after demanded columns are materialized. |
| `agent/reasoning/schema_repairs.py`: `normalize_grouping_dependencies`, `normalize_group_references`, `connect_scalar_inputs` | Apply the same evidence-grounded grouping correction during construction and bounded repair, and reconnect an explicitly referenced population with its proved scalar reference. |
| `agent/reasoning/tot_controller.py`: `deterministic_repair` | Normalize legacy selection annotations on isolated candidate copies. Every candidate remains reverified. |
| `agent/reasoning/engine.py`: `run` | Report specific remaining verification reasons instead of the generic bounded-repair message; invalidate the previous cache revision. |
| `config.py`, `DatabaseStore`, `ExcelConnector`, API and Sources/Overview pages | Restore MySQL and CSV through existing source interfaces and display them correctly. |

No new IR, planner framework, SQL template, dependency, dataset binding, speculative relationship, or verification bypass was added. Existing clause ownership, clarification handling, NULL behavior, source evidence, operation signatures, output contracts, and repair progress checks remain enforced.

## Isolation and regression results

[diagnose_planning_pipeline.py](../scripts/diagnose_planning_pipeline.py) constructs typed plans through the existing IR interfaces. Each plan is verified, compact-encoded, parsed and materialized through `RequirementExtractor`, reverified, compiled, artifact-certified, executed through the real SQLite connector, and compared with an independently written SQL query.

Three independently named synthetic schemas include spaced identifiers. Eleven operations per schema cover retrieval, equality filtering, numeric comparison, date filtering, scalar aggregation, grouping, numeric sorting, date sorting, limiting, verified multi-table joins, and comparative aggregation.

- Before: **30/33 passed**; all three valid date-sort plans failed verification.
- After: **33/33 passed**, including requirement meaning, source bindings, field types, lineage, SQL certification, execution, and result values.
- [Final matrix](../artifacts/system-planning-matrix-release.json) records the complete intermediate artifacts.
- [test_system_planning_contracts.py](../tests/test_system_planning_contracts.py) adds 25 regressions, including unit preservation, shared grammar, legacy patch references, temporal operations, required date boundaries, grouping corrections, real-field collision protection, explicit source aliases, scalar-population reconnection, non-scalar rejection, and actual SQL execution.
- CSV upload, cold restoration, and analytical execution are covered; the prior CSV execution rejection was replaced with real execution.
- **Full Python suite: 1,093 passed, one existing Starlette/httpx deprecation warning**, in 177.23 seconds. [Output](../artifacts/system-planning-final-all.txt), [JUnit](../artifacts/system-planning-final-all.xml).
- Frontend: TypeScript passes; six stream tests pass. The standard Vite config bundler hits a sandbox parent-directory access restriction. The supported `--configLoader runner` build succeeds without changing app configuration. [Build](../artifacts/system-planning-frontend-final-build.txt), [stream tests](../artifacts/system-planning-frontend-tests.txt).

## Fresh live execution and performance

These runs use the unchanged configured Ollama models. SQL runs execute against disposable SQLite data; the workbook runs use the actual uploaded 1,500-row file. Delivery pagination is checked against the complete frozen result, not only its first 100 rows.

| Question/operation | Before | After | Result |
| --- | ---: | ---: | --- |
| Workbook Region/Product retrieval | 69.26 s | 58.94 s | All 1,500 rows match the uploaded file. |
| Workbook sum of UnitPrice | Not measured | 0.047 s | Correct; existing deterministic planner, no model call required. |
| SQL id/value retrieval | 125.71 s | 134.87 s | Correct; one planning and one SQL-model call. |
| SQL value > 5 | 120.93 s | 131.42 s | Correct: ids 2 and 4. |
| SQL sum(value) | 6.97 s | 8.08 s | Correct: 25; deterministic plan, one SQL-model call. |
| SQL sum(value) by band | Failed, 163.03 s, two planning calls | Passed, 146.19 s, one planning and one SQL-model call | x=10, y=3, z=12. |
| Natural-language comparative aggregate | Not measured | Failed safely, 248.30 s | Model emits self-comparison and missing output/reference operations. |
| Explicitly staged comparative aggregate | Failed safely, 302.57 s | Passed, 287.40 s | x=10, z=12, reference mean 8.333333333333334; successful structural repair. |

These are observed single-run latencies, not evidence of a general speedup. Model loading and inference dominate. The common 30 matrix cases took 1.50 seconds before and 2.67 seconds afterward in separate runs with different concurrent load and additional trace checks; those timings are not a controlled compiler-performance comparison.

In the successful fresh staged comparison, model calls consume 286.86 of 287.40 seconds. Verification takes 0.104 seconds and SQL execution 0.058 seconds. No timeout increase was used to obtain this result.

The exact retained grouping failure also repairs **two failures to zero in 0.090 seconds**, with no model call, and executes correctly against its original disposable database. [Complete replay](../artifacts/system-planning-grouping-replay.json). This replay is explicitly separate from fresh inference.

Fresh evidence: [SQL initial run](../artifacts/system-planning-live-synthetic.json), [SQL after run](../artifacts/system-planning-live-synthetic-after.json), [workbook before](../artifacts/system-planning-live-before.json), [workbook after](../artifacts/system-planning-live-workbook-after.json). Each includes questions, raw proposals, schema evidence, requirements, constructed IR, candidate errors/repairs, verification, SQL candidates where applicable, execution results, and stage/model latency. The workbook backend correctly uses its existing dataframe compiler rather than SQL.

The first explicitly staged comparative question exposed the additional binding defects above and failed safely in 302.57 seconds: [staged comparison](../artifacts/system-planning-live-staged-comparison.json). Replaying that exact real model response through the corrected construction and bounded repair now produces x=10 and z=12, with reference mean 8.333333333333334, in 0.237 seconds, without another model call. [Complete staged replay](../artifacts/system-planning-staged-replay.json). The fresh inference run after these corrections also returns those correct results in 287.40 seconds: [final staged comparison](../artifacts/system-planning-live-staged-final.json). **The initial model-response JSON is identical in both live runs**; construction and repair account for the changed outcome. It accepts one deterministic repair and makes no model-assisted planning repair. The configured SQL model is called twice, both proposals fail certification, and the existing verified deterministic SQL compiler fallback executes. This is not evidence that the SQL model generated correct complex SQL.

## Failure classification and unresolved work

- **Verifier defect:** the reproduced blanket temporal-predicate rule is corrected.
- **IR-construction/codec defects:** literal metadata loss, per-expression grammar mismatch, and ordinary grouping dependency tokens are corrected and regression-tested.
- **Invalid model output:** the remaining natural-language comparison omits the independent population and compares one expression with itself. It is blocked, with precise reasons. Structural normalization cannot safely invent its missing interpretation.
- **SQL certification limitation:** the successful staged comparison executes certified compiler SQL after both configured SQL-model proposals cannot be certified. Rejection does not establish that their results would be wrong; the certifier cannot prove their equivalence. The deterministic fallback preserves correct execution.
- **Parser defects:** no JSON parser defect was established; compact encoding/schema incompatibilities are identified separately above.
- **Missing schema/connection evidence:** the saved SQL Server source fails discovery with SQLSTATE `08001`, “Encryption not supported on the client” / “No credentials are available in the security package.” No SQL executes. [Fresh connection evidence](../artifacts/system-planning-live-sqlserver.json). This is an observed environmental/connection blocker, not proof that the saved server is down.
- **Unsupported operations:** capability checks remain active, including rejection of date parsing on unsupported SQL backends.
- **Genuine ambiguity:** existing explicit clarification and unresolved-source behavior remains covered by the suite. No dataset-specific interpretation was added to force comparative success.
- No saved MySQL service is available for a fresh MySQL execution test. Its connector/API activation, compiler, bind safety, and frontend paths are tested, but live server validation remains outstanding.
- Live analytical runs instantiate fresh application components rather than restarting an existing user server. A two-second probe of `127.0.0.1:8000/api/health` timed out; no running process was stopped. Restart any already-running Atlas backend to load the source changes. Browser interaction was not validated; API regressions, TypeScript, stream tests, and production frontend compilation pass.

The repairs restore confirmed shared contracts and successful basic execution. Reliable execution of arbitrary complex model interpretations and successful live SQL Server integration remain unproven.
