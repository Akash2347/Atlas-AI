# Atlas architectural repair — implementation and evidence

Validation is still in progress. This report will be updated with the final live matrix; a passing SQL statement alone is not treated as analytical correctness.

## 1. Incident findings

| Incident | Earliest confirmed defect or missing evidence | Implementation and evidence |
|---|---|---|
| A: numerical ranking | The retained three/five-result graphs lose grouping aliases, projected labels, immediate-input bindings, or entity grain. The original selection parser already recognizes “six”; the numerical value alone is not the root cause. | Normalize explicitly renamed grouping fields before constructing grain. Preserve schema-verified keys and lineage through existing repair. Parameterized regression counts and labels are in `test_architectural_repair.py`. Exact retained proposals are in `architecture-ranking-incidents.json`; the exact six-result historical proposal was not found. |
| B: source selection | The orchestrator turns an equal preliminary score directly into a manual source question. Name scores can also win before complete field and temporal coverage is checked. | Rank complete connected scopes by requested field, metric, entity-key, reference-key, and temporal coverage. Inspect ties with the existing local semantic selector. Canonical selection requires proof of identical physical population and access identity. Distinct indistinguishable populations return `SOURCE_UNRESOLVED`, without a source-selection prompt. |
| C: clarification contamination | `ReasoningEngine.run` concatenates the source response into the analytical question before decomposition. | Keep the original question and clause IDs. Persist typed responses with explicit targets; apply source responses to discovered scope and definitions to semantic context. Include responses in cache identity. Migrate legacy untyped source prompts, reject consumed responses, and discard stale clarification when a new analytical question starts. |
| D: city comparison | Request `47ee2291-48db-40ea-a9c8-d4e4bcdca7ad` contains one SQL table, no city field, no restaurant identity key, and no relationships. Its model computes both means at the same location grain. | Do not invent a city binding or reinterpret location as city. Preserve full reference-key evidence during schema selection; accept verified group keys and FK equivalents when present. The captured request remains correctly unresolved. Its context is saved in `architecture-reference-incident-context.json`. |
| E: comparative aggregation | Retained candidates contain aggregate operators serialized as binary operations, disconnected references, bare/non-boolean predicates, missing grouping projections, and invalid aggregate joins. | Retain existing operator normalization and independent verification. Complete bare aggregate join keys only from a unique complete key and identical lineage. Verify reference grain, complete composite keys, actual measure identity, weighting, and comparison consumption. Execute independent SQL/dataframe weighting oracles. |
| F: ineffective repair | Fingerprints can change while verifier failures do not. An unchanged error set on a different graph was counted as progress. No-op deterministic passes were not separately visible. | Require strict error-set improvement or full verification. Keep candidate copies isolated. Reject new violations and repeated invalid candidates. Separate no-op, failed deterministic, failed model, progressing, and successful repair counters. A fresh malformed year candidate now repairs and executes correctly without another model call. |

## 2. Shared architectural defects

The confirmed common defects are premature routing, clarification text entering analytical intent, incomplete compact expression vocabulary, alias construction preceding grain normalization, incomplete reference-population proofs, and repair progress measured partly by candidate identity rather than verified improvement.

Two further numerical defects were reproduced: a fresh threshold candidate reversed the literal and named field, then repeated the error during model repair. A minimal deterministic correction now uses the explicitly named inspected field, numeric literal, and requested comparison; conditional OR/NOT predicates are left for semantic repair. The independent location-literal parser also treated ?at least/most N? as a location value; it now excludes those recognized numerical comparisons.

An additional live defect was reproduced: a year restriction was represented using `VAR_SAMP(timestamp)`. Compact date operations now have short, typed syntax, and an unambiguous whole-year predicate can be reconstructed from the actual request and inspected date binding. Other conjunctive numeric filters are retained. Ambiguous date bindings, OR conditions, fiscal boundaries that differ from a calendar year, and unsupported backend operations are not guessed.

## 3. Request lifecycle traced

| Stage | Existing implementation inspected |
|---|---|
| User message | FastAPI chat/SSE handler in `web_api/server.py` |
| Conversation restoration | `CHATS.get_messages`, private `pending_analysis`, `PendingAnalysis.from_dict`, `ReasoningEngine.run` |
| Decomposition | `clause_coverage.decompose_question` |
| Requirement extraction | `RequirementExtractor.propose` and `_parse_proposal` |
| Numerical/temporal interpretation | `selection_facts`, `quantitative_context`, calendar and recorded-period policies |
| Schema discovery | `DataAgent.build_schema_context`, SQL catalog inspection, dataframe inspection |
| Source ranking/selection | `rank_sources`, `rank_table_groups`, `select_best_source`, existing semantic selector |
| Relationship discovery | Connector catalog relationships and validated business metadata |
| Semantic binding | Aggregate definition bindings, canonical column binding, group reference bindings |
| Compact planning | Configured Qwen `generate_analysis` |
| IR expansion | `expand_plan`, `expand_node`, `expand_expression` |
| Typed expressions | `Expression.structure`, operator signatures, `expression_type` |
| Dependency graph | `AnalyticalPlan.topological`, graph reuse and ancestry |
| Grain and lineage | `build_shapes`, `FieldInfo`, complete unique keys, entity-grain verification |
| Output contract | Compact materialization, existing projection restoration, inferred types |
| Coverage | Clause coverage, executable witnesses, quantitative and reference verification |
| Deterministic repair | `deterministic_repair` and existing schema/grain repair helpers |
| Model repair | Bounded `ToTController.search`, targeted operation patches |
| SQL generation | AST compilation plus configured OmniSQL proposals |
| SQL validation | Compiled-artifact certification and existing SQL safety validation |
| Execution | `SQLExecutor`, read-only connectors, dataframe execution |
| Result verification | `verify_result`, complete result snapshots and output contracts |

No second planning framework or execution bypass was introduced.

## 4. Files and functions changed

| File | Principal functions/classes |
|---|---|
| `agent/orchestrator.py` | `DataAgent._ask` |
| `agent/source_ranker.py` | `select_best_source`, coverage, population-equivalence and indistinguishability helpers |
| `agent/planner.py` | `_select_source_semantically` |
| `agent/reasoning/ambiguity_resolver.py` | `ClarificationResponse`, `PendingAnalysis`, `apply_clarifications`, source-question/new-question classification |
| `agent/reasoning/engine.py` | `run`, clarification/restoration, unresolved-source handling, proposal accounting |
| `agent/reasoning/deterministic_planner.py` | `PlanningDecision`, `resolve_deterministic` |
| `agent/reasoning/question_operations.py` | Count grammar, `_selection_count`, `selection_facts` |
| `agent/reasoning/quantitative_semantics.py` | `request_now`, `temporal_facts`, `quantitative_context` |
| `agent/reasoning/planning_wire.py` | Date expression codec/grammar, `expand_node`, compact instructions |
| `agent/reasoning/requirements.py` | `propose`, schema scope, targeted clarification/reference evidence |
| `agent/reasoning/relative_means.py` | Group requests, complete bindings, FK-equivalent key origins |
| `agent/reasoning/schema_repairs.py` | `complete_bare_join_key`, `repair_calendar_predicates`, `repair_question_comparisons` |
| `agent/reasoning/tot_controller.py` | `deterministic_repair`, `search` |
| `agent/verification/entity_grain.py` | `requested_entity_sources` recognizes “identify” |
| `agent/verification/plan_verifier.py` | `Context.error` supplies structured invariant/input evidence |
| `agent/verification/question_constraints.py` | `explicit_filter_values` separates numerical bounds from location literals |
| `agent/verification/quantitative_verifier.py` | Temporal coverage and `verify_group_reference` |
| `scripts/validate_quantitative_matrix.py` | Thirteen independent live cases, primary orchestrator path, context follow-up, category reruns |
| Tests | New architectural regressions; existing routing-contract tests updated to require unresolved status instead of manual source selection; legacy resume assertions retained |
| `config.py` | Restore existing planner/transport configuration names removed by concurrent edits; documented planning and repair defaults retained |
| `.env` | Stall-guard and model-retention calibration based on measured cold-load and RAM failures; user endpoint preserved after explicit instruction |

The workspace has no Git metadata. Original source snapshots and a change manifest are retained under `artifacts/architecture-original` and `artifacts/architecture-change-manifest.json` for review.

## 5–12. Resulting behavior

**Routing:** Complete requirement coverage precedes name scores. FK-connected groups remain available; incomplete coverage reopens the discovered catalog. Equal schemas do not establish replica equivalence. SQL Server is not preferred over spreadsheets. No automatic combination of distinct populations was added.

**Clarification:** Source metadata is separate from question clauses. Metric replies replace only their declared request-local definitions; temporal replies update request-local timezone or a previously vague recent period. Original explicit temporal restrictions remain authoritative. Workspace metadata is copied and remains unchanged. Scope ownership, expiry, schema revalidation, stale-question isolation, and consumed-response checks remain enforced. A model-generated manual source prompt is converted to unresolved-source status.

**Numbers and time:** Ranking and last-N temporal windows are distinct. Larger English and grouped digit counts retain their complete value and entity phrase. Spelled temporal windows use calendar arithmetic. Clock literals preserve seconds and fractional precision. Calendar comparison policies continue to prove their own populations; an ordinary “compare” cannot bypass a single year/window restriction. Date extraction, truncation, offsets, and differences have compact typed forms.

**Typing:** Existing strict IR/operator validation and final verification remain mandatory. New date forms expand into the existing `Expression`, rather than a parallel expression system. Invalid calendar units and unsupported backend capabilities remain errors.

**Grouping/grain:** Physical grouping references are mapped to an explicitly supplied output alias before grain is constructed. Existing entity-key and lineage restoration remain active. No display-name uniqueness is inferred.

**References:** A keyed group entity takes precedence over an unverified display label. Full composite keys and FK-equivalent bindings are preserved. Full-partition windows and independent grouped means are supported. Running windows, unrelated measures, unused references, and incorrect entity/observation weighting are rejected.

**Joins:** Existing physical relationship validation remains independent. Bare aggregate join predicates can be completed only when exactly one complete equality is proved by available unique keys and lineage. Ambiguous bindings and fabricated relationships remain invalid.

**Contracts/repair:** Final contracts still have to match executable output fields and real requirement witnesses. Repairs are isolated, completely reverified, accepted only on verified progress, and bounded by the existing budgets. Additional counters expose failed and no-op repair work.

## 13. Regression evidence

See `tests/test_architectural_repair.py` and the XML/text reports in `artifacts/architecture-*.xml` / `.txt`. Parameterized synthetic names, keys, counts, backends, composite group identities, and temporal boundaries exercise shared production logic.

Independent execution tests compare SQL and dataframe results against Python calculations with unequal observation counts. These catch the difference between observation means and means of entity metrics.

The live year-failure candidate is also replayed against its retained fixture in `architecture-live-year-repair.json`: full verification passes, one deterministic repair succeeds, zero fresh model calls are used, and all sixteen returned rows match the independent oracle. The reversed live threshold candidate is replayed in `architecture-live-threshold-repair.json`: one deterministic repair, no fresh model calls, certified SQL, and all eighteen rows match the independent oracle. Both are replays of captured live candidates, not fresh model-generation claims.

## 14. Existing suite

Initial baseline: 975 passing Python tests. The first complete post-change run passed 1,044 tests. A later complete run passed 1,056 tests. The latest focused boundary/transport/harness run passed 118 tests; the final complete run is in progress. Six frontend streaming tests passed. No existing test was deleted; source-routing assertions were changed to the explicitly requested unresolved-source contract, and persisted legacy source clarification remains tested.

## 15. Fresh live checks

The saved SQL Server endpoint accepts TCP connections. ODBC fails before schema discovery with `08001`, “Encryption not supported on the client,” and “No credentials are available in the security package.” Authentication, TLS options, and database rows were not changed. Therefore no success against the saved production database is claimed.

The user confirmed concurrent configuration edits and asked that their changes be preserved. Test processes override only `OLLAMA_HOST` to the local endpoint; saved endpoint preferences remain intact. Three missing configuration names required by existing callers were restored with their previously documented defaults.

Both required local models were discovered on `127.0.0.1:11434`. A fresh Qwen proposal on the captured city schema remains invalid because the reference group is absent. A separate fresh OmniSQL proposal passes AST certification; that smoke proposal was not executed against the blocked database.

The first synthetic live aggregation returned the independently correct total. The initial threshold attempt hit the cold-load stall guard, and the initial year attempt exposed the compact-date defect described above. Those failures remain in `architecture-live-matrix.json`; final reruns will be reported separately, without overwriting them.

## 16. Performance

The parser comparison in `architecture-parser-comparison.json` shows `[8, 4]` becoming the correct single row limit `[8]` for a mixed ranking/window request, and a partial count `[1]` becoming `[117]` for a larger English count. “Six” remains correctly interpreted before and after.

The initial correct local aggregation took approximately 240 seconds and two model calls. Its cold Qwen first token took 57.3 seconds. A subsequent request timed out before its first token at the saved 60-second stall threshold while Ollama was still initializing/processing the prompt. `architecture-stall-calibration.json` records the evidence for changing only that guard to 120 seconds; the 300-second operation limit is unchanged.

A later run reached 97% RAM usage with only 416 MB available and was stopped with its partial evidence saved. Both cached test models were released. Retention was set to zero to avoid holding both 7B models in RAM between requests; selections, token allowances, and context ceilings were retained. Subsequent inspection showed a separate Java application using approximately 10.7 GB while Ollama had no resident models. The user was asked to free that application if possible; no unrelated process was stopped.

There is no comparable paired live baseline establishing an end-to-end speedup. Historical remote-host timings are not comparable to these local CPU/GPU measurements. The existing per-stage/model token, generation, verification, repair and execution metrics are retained in each live result.

## 17. Limitations and external dependencies

Missing entity/group fields and relationships cannot be repaired by inventing them. The captured city question is not answerable from its recorded scope. Distinct equally supported populations remain unresolved when a unique answer cannot be established; no arbitrary configured-source preference or unrelated-data merge was added.

Backend capability checks remain authoritative, including SQLite timestamp precision limitations. Python connector/compiler tests do not establish live success across every database product. The current application activation policy permits SQL Server and Excel; existing MySQL/CSV activation restrictions were preserved.

## 18. Acceptance status

Do not interpret passing regression tests, replay success, or SQL generation as complete acceptance. Final acceptance must distinguish implemented/verified repairs, fresh live outcomes, unsupported operations, unresolved semantic evidence, and the blocked saved database connection. Final status will be filled after the fresh matrix completes.
