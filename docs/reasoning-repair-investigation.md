# Analytical reasoning repair: investigation before implementation

Pipeline: `web_api/server.py` loads conversation and authorized workspace sources;
`DataAgent.build_schema_context` inspects connectors/dataframes and applies business
metadata; `_ask` uses source ranking/resolution and `_run_verified` calls
`ReasoningEngine.run`. The engine performs decomposition/deterministic planning,
then `RequirementExtractor.propose` builds physical schema context and invokes the
existing schema model through `LLMProvider.generate_analysis`. Parsed IR passes
`ToTController.search`, deterministic repair and `verify_plan`. SQLCompiler builds
SQLGlot CTEs; model SQL proposals must pass compiled equivalence and safety checks.
DataFrameCompiler handles spreadsheets. Execution and result verification follow.
Learning, discovery, SQL dialect adapters and execution safeguards stay in place.

Confirmed causes:

* Saved `data/analysis_proposals` contain model-generated binary SUM/AVG with one
  argument. `Expression` exposes an independent kind/operator vocabulary and only
  checks leaf structure. `normalize_expression_wire` handles unary/date syntax,
  but not aggregate tagging. `expression_type` reports these malformed signatures
  as UNRESOLVED backend capabilities. ToT then suppresses model repair for them.
* `expression_type` produces the immediate-input errors. Saved proposals reference
  independently aggregated branches directly from unary filters, omit projected
  grouping keys, and later join on keys those aggregations destroyed. These are
  invalid plans, not evidence that immediate-input validation should be relaxed.
  Existing shapes already track types, physical provenance, nullable fields and
  keys; preserve and enrich this system rather than add a parallel lineage model.
* `verify_plan` produces the disconnected-operation error. The IR already checks
  missing dependencies and cycles and topologically sorts every node. Existing
  repair must not bypass an aggregation or silently join unrelated branches.
* `clarification_questions` treats capabilities, relationship errors, missing
  preservation and time errors as user ambiguity. Compiler CapabilityError also
  directly generates clarification. Neither proves a missing user definition.
* `select_planning_schema` retains complete relationship components and disables
  selection whenever any history exists. It has no column relevance fallback or
  compact component alternative. The provider reserves output tokens but reports
  no actual budgets when rejecting context. Its growth ceiling is the maximum of
  the two configured contexts; raising one does not reduce oversized repair input.
* The verified extractor unconditionally sends eight recent messages, unlike
  `QueryPlanner._is_contextual_followup`. That is a confirmed cross-request context
  exposure path, not proof that a particular saved graph was caused by history.
  Cache keys include question/schema/authorization/history and cached plans are
  reverified: no evidence of a cache collision. A shared mutable extractor also
  retains proposal diagnostics, so use a request-local extractor.

Change scope: operator registry, IR proposal grammar/runtime validation, wire
normalization, verifier diagnostics, clarification classification, ToT repair
eligibility/evidence, planning context selection/capacity, provider diagnostics,
request history/state isolation, regression tests and this report. Compilation
continues to require a fully verified graph. No source-specific rules, new models,
dependencies, endpoints, SQL templates or frontend contract replacements.

Compatibility risks: malformed legacy expressions must remain rejected unless
their exact operand structure proves an equivalent normalization; narrowing schema
must retain ties, complete columns, relationship paths and allow evidence-driven
expansion; follow-ups and explicit clarification evidence must retain history.

Baseline note: pytest's default temporary directory is inaccessible in this
workspace sandbox; checks use a workspace-local `--basetemp` instead.
