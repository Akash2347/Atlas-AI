"""Single verified planning path used by the API. No legacy SQL retry loop."""
from __future__ import annotations

import json
import logging
import re
from time import monotonic, perf_counter, time

from pydantic import ValidationError

from agent.compilation.dialect_registry import CapabilityError, REGISTRY
from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.llm_provider import ModelOutputTruncated
from agent.query_history import record_query
from agent.reasoning.ambiguity_resolver import clarification_questions, PendingAnalysis
from agent.reasoning.clause_coverage import (
    clause_diagnostics,
    ClauseAssociationError,
    decompose_question,
    migrate_legacy_associations,
)
from agent.reasoning.deterministic_planner import resolve_deterministic
from agent.reasoning.plan_state import PlanState, WorkflowState as S
from agent.reasoning.planning_wire import CompactPlanError
from agent.reasoning.requirements import RequirementExtractor
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import (
    active_budget,
    BudgetExceeded,
    ExecutionBudget,
)
from agent.runtime.reasoning_cache import fingerprint, ReasoningCache
from agent.runtime.structured_output import ModelOutputRepetition
from agent.schemas import ChatResponse
from agent.verification.compiled_query_verifier import (
    verify_dataframe_artifact,
    verify_sql_artifact,
)
from agent.verification.constraint_registry import Diagnostic, Status
from agent.verification.result_verifier import verify_result
from config import (
    ACTIVE_SPREADSHEET_EXTENSIONS,
    ACTIVE_SQL_SOURCE_TYPES,
    ATLAS_CLARIFICATION_TTL_SECONDS,
    ATLAS_PLAN_CACHE_TTL_SECONDS,
    ATLAS_SQL_FALLBACK_MAX_CALLS,
    MAX_RESULT_ROWS,
    OLLAMA_SCHEMA_MODEL,
)
from execution.sql_executor import SQLExecutor

LOG = logging.getLogger("atlas.performance")


class ReasoningEngine:
    def __init__(self, provider):
        self.provider = provider
        self.cache = ReasoningCache(ttl=ATLAS_PLAN_CACHE_TTL_SECONDS)
        self.fragments = ReasoningCache(ttl=ATLAS_PLAN_CACHE_TTL_SECONDS)
        self.compilations = ReasoningCache(ttl=ATLAS_PLAN_CACHE_TTL_SECONDS)
        self.pending = ReasoningCache(ttl=ATLAS_CLARIFICATION_TTL_SECONDS)

    def run(self, question, schema, connectors, sheets, *, history=None, callback=None,
            scope="local", authorization="local", resume_id=None, pending_state=None, mode="exploratory", planning_decision=None):
        started = perf_counter()
        budget = active_budget.get() or ExecutionBudget.configured()
        if mode not in {"strict", "exploratory"}:
            raise ValueError("Unknown analytical policy")
        mode = "exploratory"
        token = active_budget.set(budget)
        state = PlanState(callback=callback)
        metrics = {"model_calls": 0, "reasoning_model_calls": 0, "sql_generation_calls": 0,
                   "cache_hits": 0, "tot_branches": 0, "repair_attempts": 0,
                   "verification_seconds": 0.0, "compilation_seconds": 0.0, "execution_seconds": 0.0,
                   "sql_repair_attempts": 0}
        from agent.planner import QueryPlanner
        from agent.reasoning.ambiguity_resolver import starts_new_analysis
        if resume_id and starts_new_analysis(question):
            resume_id, pending_state = None, None
        history = list(history or []) if resume_id or QueryPlanner._is_contextual_followup(question) else []
        extractor = RequirementExtractor(self.provider)
        LOG.info(
            "analysis_mode effective=%s request_id=%s",
            mode,
            budget.request_id,
        )
        schema_key = fingerprint(schema)
        from metadata.ontology import runtime_diagnostics
        ontology_runtime = runtime_diagnostics()
        LOG.info("ontology_request request_id=%s configuration=%s", budget.request_id, json.dumps(ontology_runtime))
        resume_schema_key = schema.get("workspace_schema_fingerprint", schema_key)
        plan, search, controller = None, None, None
        planning_start = None
        last_diagnostics = []
        malformed_graphs = set()
        ordering_summary = None
        clarifications = []

        def finish(plan, result):
            from agent.verification.question_constraints import metric_resolution_schema
            resolution_schema = metric_resolution_schema(question, schema)
            resolutions = resolution_schema.get("metric_resolutions", [])
            inferred = [m for m in resolutions if m.get("semantic_state") == "INFERRED"]
            executed = result.get("verification", {}).get("status") == "VERIFIED"
            result["metric_resolution"] = {"state": ("INFERRED" if inferred else "VERIFIED") if executed else "UNSUPPORTED",
                "metrics": resolutions, "outcomes": resolution_schema.get("metric_resolution_outcomes", []), "question": question,
                "ontology": ontology_runtime}
            LOG.info("ontology_resolution request_id=%s candidate_count=%d outcomes=%s", budget.request_id,
                sum(o.get("candidate_expression") is not None for o in result["metric_resolution"]["outcomes"]),
                json.dumps([{key: o.get(key) for key in ("concept_id", "semantic_state", "execution_authorized")} for o in result["metric_resolution"]["outcomes"]]))
            if not executed and any(outcome["outcome"] == "AMBIGUOUS" for outcome in result["metric_resolution"]["outcomes"]):
                result["metric_resolution"]["state"] = "AMBIGUOUS"
            if executed and inferred:
                result["assumptions"] = list(result.get("assumptions") or []) + list(dict.fromkeys(
                    assumption for metric in inferred for assumption in metric.get("assumptions", [metric["definition"]])))
                result.setdefault("limitations", []).append("Business meaning is inferred under an explicitly enabled policy; structural and SQL verification do not approve that meaning.")
            if schema.get("inactive_metric_definitions"):
                result.setdefault("limitations", []).append(schema["inactive_metric_definitions"])
            if schema.get("inactive_business_metadata_sources"):
                result.setdefault("limitations", []).append("Saved relationship/key metadata for inactive sources was preserved but was not applied to this analysis.")
            audit = result.setdefault("analysis_audit", {})
            audit["semantic_resolution"] = {"request_id": budget.request_id,
                "schema_policy_fingerprint": schema_key, "outcomes": result["metric_resolution"]["outcomes"],
                "proposal_source": "conditional Qwen ontology grounding and existing structured planner" if metrics.get("ontology_grounding_model_calls")
                    else "deterministic semantic grounding; existing structured planner"}
            if schema.get("_ontology_proposals"):
                audit["ontology_proposals"] = schema["_ontology_proposals"]
            if extractor.metric_resolutions:
                audit["metric_resolutions"] = extractor.metric_resolutions
            if controller is not None:
                audit["candidate_search"] = controller.records
            candidate = search.plan if search is not None else getattr(controller, "last_plan", extractor.last_plan)
            if candidate is not None:
                audit["last_plan"] = candidate.model_dump(mode="json")
                from agent.verification.plan_verifier import verify_plan
                from agent.verification.question_constraints import _words
                candidate_report, candidate_context = verify_plan(candidate, schema, question, history)
                structurally_valid = all(d.constraint == "business_definition" and d.category == "USER_AMBIGUITY"
                                         for d in candidate_report.failures)
                result["metric_resolution"]["candidates"] = [
                    {"metric": named.name, "expression": named.expression.model_dump(mode="json"),
                     "provenance": sorted(candidate_context.shapes[node.id].fields[named.name].provenance),
                     "origin": "model_or_planner_proposal", "semantic_state": "UNSUPPORTED",
                     "structurally_valid": structurally_valid,
                     "validation_diagnostics": [d.model_dump(mode="json") for d in candidate_report.failures][:16],
                     "execution_permitted": False,
                     "limitation": "A proposal is not an approved business definition or an authorized proxy."}
                    for node in candidate.nodes for named in node.expressions
                    if named.expression.kind in {"aggregate", "binary"}
                    and set(_words(named.name)).intersection(_words(question))][:8]
                if extractor.metric_resolutions:
                    from agent.verification.plan_verifier import verify_plan
                    from agent.verification.question_constraints import metric_expression_identity
                    from agent.reasoning.analytical_ir import Expression
                    report, context = verify_plan(candidate, schema, question, history)
                    audit["metric_resolutions"] = [{**metric, "implementations": [
                        {"node": node.id, "output": named.name, "input_nodes": node.inputs,
                         "output_grain": node.group_by if node.kind == "aggregate" else node.grain,
                         "provenance": sorted(context.shapes[node.id].fields[named.name].provenance)}
                        for node in candidate.nodes for named in node.expressions
                        if metric_expression_identity(candidate, named.expression, computed=context.metric_equivalences) == metric_expression_identity(
                            candidate, Expression.model_validate(metric["expression"]), metric["source_bindings"], computed=context.metric_equivalences)],
                        "plan_verified": report.verified} for metric in extractor.metric_resolutions]
            import os
            if os.getenv("ATLAS_DEBUG_ERRORS") == "1":
                result.setdefault("analysis_audit", {})["schema_context"] = schema
                if extractor.proposal_outputs:
                    result["analysis_audit"]["analytical_proposals"] = list(extractor.proposal_outputs)
                if extractor.context_diagnostics:
                    audit["planning_context"] = extractor.context_diagnostics
            error = result.get("error")
            if error:
                error.setdefault("category", {
                    "MODEL_CONTEXT_CAPACITY": "CONTEXT_CAPACITY_FAILURE",
                    "SCHEMA_EVIDENCE_INSUFFICIENT": "SCHEMA_RESOLUTION_FAILURE",
                    "MODEL_DEADLINE": "MODEL_OUTPUT_FAILURE", "MODEL_STALL": "MODEL_OUTPUT_FAILURE", "MODEL_CONNECTION_TIMEOUT": "MODEL_OUTPUT_FAILURE",
                    "MODEL_RESOURCE_EXHAUSTED": "MODEL_OUTPUT_FAILURE",
                    "MODEL_OUTPUT_INVALID": last_diagnostics[0]["category"] if last_diagnostics else "MODEL_OUTPUT_FAILURE",
                    "PLAN_REPAIR_NO_PROGRESS": last_diagnostics[0]["category"] if last_diagnostics else "MODEL_OUTPUT_FAILURE",
                    "MODEL_OUTPUT_LIMIT": "MODEL_OUTPUT_FAILURE", "MODEL_OUTPUT_REPETITION": "MODEL_OUTPUT_FAILURE",
                    "SQL_COMPILATION_FAILED": "SQL_COMPILATION_FAILURE",
                }.get(error.get("code"), "GRAPH_VALIDATION_FAILURE" if search and any(
                    d.category == "GRAPH_VALIDATION_FAILURE" for d in search.report.failures) else
                    "EXECUTION_FAILURE" if "execution" in str(error.get("stage", "")) else "IR_VALIDATION_FAILURE"))
            if budget.sql_proposals:
                result.setdefault("analysis_audit", {})["sql_candidates"] = list(budget.sql_proposals)
            metrics.setdefault("planner_seconds", perf_counter() - planning_start if planning_start is not None else 0.0)
            metrics.update(reasoning_model_calls=budget.reasoning_calls, sql_generation_calls=budget.sql_calls,
                           model_calls=budget.reasoning_calls + budget.sql_calls,
                           prompt_tokens=budget.prompt_tokens if budget.token_usage_available else None,
                           completion_tokens=budget.completion_tokens if budget.token_usage_available else None,
                           engine_seconds=perf_counter() - started,
                           total_seconds=monotonic() - budget.started,
                           model_seconds=budget.model_seconds,
                           request_id=budget.request_id,
                           stages=dict(budget.stages), remaining_budget=budget.remaining if budget.timeout_seconds is not None else None,
                           model_metrics=list(budget.model_metrics),
                           resources=dict(budget.resource_metrics),
                           structural_candidate_attempts=budget.structural_candidate_attempts,
                           workflow_state=state.state.value)
            metrics.update(budget.repair_metrics)
            metrics["repair_attempts"] = budget.repair_metrics.get("deterministic_repair_candidates", 0) + budget.repair_metrics.get("model_assisted_repair_attempts", 0)
            result["performance"] = dict(metrics)
            result["workflow"] = state.transitions
            LOG.info("verified_analysis metrics=%s", json.dumps(metrics))
            return plan, result, metrics

        def unresolved_evidence(questions, diagnostics=None):
            questions = list(dict.fromkeys(questions))[:12]
            from agent.reasoning.ambiguity_resolver import source_scope_question
            if any(source_scope_question(text) for text in questions):
                return unresolved_source({"reason": "The proposed interpretation did not establish a unique source scope",
                                          "diagnostics": diagnostics or []})
            from agent.reasoning.ambiguity_resolver import unavailable_evidence_reason
            strategy = getattr(planning_decision, "strategy", "")
            reasons = [unavailable_evidence_reason(text, next(
                (item["constraint"] for item in diagnostics or [] if item.get("reason") == text),
                strategy if strategy.endswith("_clarification") else "analytical_definition")) for text in questions]
            state.move(S.UNRESOLVED, "Available evidence cannot establish a verified answer")
            response = ChatResponse(answer="Cannot answer from the available evidence: " +
                                    " ".join(list(dict.fromkeys(reasons))[:3]) + " No query was executed.")
            result = {"rows": [], "columns": [], "row_count": 0, "truncated": False, "answer": response.answer,
                      "verification": {"status": "UNRESOLVED", "category": "USER_AMBIGUITY", "diagnostics": diagnostics or []}}
            return finish(response, result)

        def unresolved_source(evidence):
            state.move(S.FAILED, "No uniquely supported source scope")
            response = ChatResponse(answer="The available evidence does not identify a unique source population for this analysis. No query was executed.")
            return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                "error": {"code": "SOURCE_UNRESOLVED", "stage": "source_routing", "evidence": evidence},
                "verification": {"status": "UNRESOLVED", "category": "SCHEMA_RESOLUTION_FAILURE"}})

        try:
            budget.check()
            state.move(S.SCHEMA_RESOLVED, "Discovered schema and source scope ready")
            if (schema.get("source_resolution") or schema.get("source_resolution_questions")) and not resume_id:
                return unresolved_source(schema.get("source_resolution") or {"reason": "Equal source evidence"})
            previous = None
            if resume_id:
                raw = self.pending.get(resume_id) or pending_state
                if not raw:
                    raise ValueError("Clarification state is unavailable; submit the complete question again")
                if raw.get("consumed"):
                    raise ValueError("This clarification response has already been consumed")
                pending = PendingAnalysis.from_dict(raw)
                if pending.id != resume_id or pending.scope != str(scope) or time() - pending.created > ATLAS_CLARIFICATION_TTL_SECONDS:
                    raise ValueError("Clarification does not belong to this analysis scope or has expired")
                if pending.schema_fingerprint == resume_schema_key:
                    previous = pending.plan
                # Always reverify against current schema/definitions; never execute stale state.
                response = pending.response(question)
                clarifications = pending.responses + [response.model_dump(mode="json")]
                history = pending.history + [{"role": "user", "content": pending.question}]
                if pending.clarification_kind == "source_scope":
                    from agent.reasoning.requirements import source_catalog
                    from agent.reasoning.deterministic_planner import resolve_scope
                    from agent.reasoning.planning_context import _select_sources
                    planning_decision = None
                    reply_scope = re.sub(r"^(?:please\s+)?(?:use|from|in)\s+(?:the\s+)?", "", question.strip().rstrip("."), flags=re.I)
                    selected = resolve_scope(reply_scope, source_catalog(schema), schema)
                    if not selected:
                        databases = schema.get("sql", {}).get("databases", {})
                        selected = [(source, metadata) for source, metadata in source_catalog(schema)
                            if source.kind == "sql" and str(databases[source.source_id].get("dialect", "")).casefold() == reply_scope.casefold()]
                    if not selected:
                        return unresolved_source({"reason": "The supplied source constraint has no discovered binding"})
                    schema = _select_sources(schema, {(s.kind, s.source_id, s.table) for s, _ in selected})
                    previous = None  # A source response must rebind the original requirements.
                    history = list(pending.history)
                    if len({source.source_id for source, _ in selected if source.kind == "sql"}) > 1:
                        from agent.source_ranker import select_best_source
                        routed = select_best_source(pending.question, schema, connectors, sheets)
                        if routed is None or routed.get("tied") or not routed.get("coverage_complete"):
                            return unresolved_source({"reason": "The supplied source constraint still leaves distinct supported populations"})
                        selected = [(source, metadata) for source, metadata in selected
                            if source.kind == routed["source"] and source.source_id == routed["database_id"]]
                        schema = _select_sources(schema, {(s.kind, s.source_id, s.table) for s, _ in selected})
                    if len(selected) == 1:
                        planning_decision = resolve_deterministic(pending.question, schema, mode=mode, source_override=selected[0][0])
                else:
                    history.append({"role": "user", "content": response.value})
                question = pending.question
                from agent.reasoning.ambiguity_resolver import apply_clarifications
                schema = apply_clarifications(schema, clarifications)
                schema_key = fingerprint(schema)
                self.pending.put(resume_id, {"consumed": True})
                mode = pending.mode
            if mode not in {"strict", "exploratory"}:
                raise ValueError("Unknown analytical verification mode")
            from metadata.ontology import enabled, ground_with_model, context as ontology_context
            if enabled() and ontology_context(question):
                grounding_calls = budget.reasoning_calls
                with budget.stage("ontology_grounding"):
                    schema = ground_with_model(self.provider, question, schema)
                metrics["ontology_grounding_model_calls"] = budget.reasoning_calls - grounding_calls
                from metadata.ontology import packs
                schema_key = fingerprint([schema, packs()])
                from agent.verification.question_constraints import metric_resolution_schema
                ontology_schema = metric_resolution_schema(question, schema)
                blocked = [o for o in ontology_schema.get("metric_resolution_outcomes", [])
                           if o.get("concept_id") and not o["execution_authorized"]]
                if blocked:
                    if any(o["outcome"] == "AMBIGUOUS" and not o.get("physical_bindings") for o in blocked):
                        return unresolved_source({"reason": "Multiple candidate tables match the requested count",
                                                  "outcomes": blocked})
                    return unresolved_evidence([o["requested_metric"] + ": " + "; ".join(
                        o["missing_information"] or o["evidence"]) for o in blocked])
            # Day AND timezone and exact context protect relative-time plans; no result cache.
            now = budget.reference_timestamp
            key = fingerprint({"question": question, "history": history, "schema": schema_key,
                               "authorization": str(authorization), "scope": str(scope) if history else "standalone", "mode": mode,
                               "date": now.date().isoformat(), "timezone": str(now.tzinfo),
                               "model": OLLAMA_SCHEMA_MODEL, "compiler": "2.21-isolated-terminal-analysis",
                               "clarifications": clarifications,
                               "source_policy": [sorted(ACTIVE_SQL_SOURCE_TYPES), sorted(ACTIVE_SPREADSHEET_EXTENSIONS)],
                               "capabilities": {k: sorted(v.capabilities) for k, v in REGISTRY.items()},
                               "budgets": [budget.max_reasoning_calls, budget.max_sql_calls, budget.max_active_candidates,
                                           budget.timeout_seconds, budget.max_repairs], "max_rows": MAX_RESULT_ROWS})
            from agent.reasoning.quantitative_semantics import quantitative_context
            relative_scope = any(fact["relative"] for fact in quantitative_context(question, schema)["temporal"])
            if relative_scope or re.search(r"\b(today|yesterday|tomorrow|now|current|last|previous|next|recent|ago|this)\b", question, re.I):
                # Relative dates may advance within a day; do not reuse their plans.
                key = fingerprint([key, now.isoformat()])
            if planning_decision is None:
                with budget.stage("question_decomposition"):
                    decompose_question(question)
                with budget.stage("deterministic_planning"):
                    planning_decision = resolve_deterministic(question, schema, history, mode=mode)
            ordering_summary = planning_decision.ordering_summary
            metrics["planning_strategy"] = planning_decision.strategy
            if clarifications and clarifications[-1]["kind"] == "source_scope" and planning_decision.plan is not None:
                metrics["planning_strategy"] = "source_scope_resumed"
            if planning_decision.unresolved_source:
                return unresolved_source(planning_decision.unresolved_source)
            if planning_decision.questions:
                return unresolved_evidence(planning_decision.questions)
            plan = self.cache.get(key)
            if plan:
                metrics["cache_hits"] += 1
                if plan.version == "2.0":
                    migrated = migrate_legacy_associations(plan, question)
                    if clause_diagnostics(migrated, question):
                        plan = None
                        metrics["legacy_plan_invalidated"] = True
                    else:
                        plan = migrated
            planning_start = perf_counter()
            def propose_candidate(previous_plan=None, diagnostics=None):
                nonlocal last_diagnostics
                feedback = diagnostics or []
                proposal_attempt = 0
                while True:
                    budget.ensure_model_capacity(repair=budget.reasoning_calls > 0)
                    if previous_plan is None and not feedback:
                        budget.repair_metrics["initial_planning_attempts"] = budget.repair_metrics.get("initial_planning_attempts", 0) + 1
                    elif proposal_attempt:
                        budget.repair_metrics["model_assisted_repair_attempts"] = budget.repair_metrics.get("model_assisted_repair_attempts", 0) + 1
                    proposal_attempt += 1
                    if not hasattr(self.provider, "_chat"):
                        budget.consume()
                    call_started = perf_counter()
                    try:
                        proposed = extractor.propose(question, schema, history, previous=previous_plan,
                                                          diagnostics=feedback, mode=mode, clarifications=clarifications)
                        metrics["wire_normalizations"] = metrics.get("wire_normalizations", 0) + extractor.last_normalizations
                        return proposed
                    except ClauseAssociationError as exc:
                        previous_plan = exc.plan
                        plan_diagnostics = exc.diagnostics
                        last_diagnostics = [d.model_dump(mode="json") for d in plan_diagnostics]
                        feedback = plan_diagnostics
                        metrics["clause_repairs"] = metrics.get("clause_repairs", 0) + 1
                        LOG.warning("clause_association_failed missing_or_invalid=%d", len(plan_diagnostics))
                        if budget.reasoning_calls >= budget.max_reasoning_calls:
                            raise
                    except ModelOutputRepetition as exc:
                        metrics["repeated_graph_proposals"] = metrics.get("repeated_graph_proposals", 0) + 1
                        LOG.warning("analysis_generation_repetition request_id=%s", budget.request_id)
                        if budget.reasoning_calls >= budget.max_reasoning_calls:
                            raise BudgetExceeded("Repeated graph generation exhausted the bounded proposal policy", code="MODEL_OUTPUT_REPETITION", stage="structured_planning") from exc
                        feedback = [Diagnostic(constraint="model_output", status=Status.INVALID, reason=str(exc),
                            repair="Reuse each identical source/aggregate/join node by ID. Every inner/outer join MUST project the fields its consumers read. Do not append repeated join chains. Finish with the requested ordering, output node and output contract.")]
                    except ModelOutputTruncated:
                        metrics["truncated_proposals"] = metrics.get("truncated_proposals", 0) + 1
                        if metrics["truncated_proposals"] >= 2 or budget.reasoning_calls >= budget.max_reasoning_calls:
                            raise  # Preserve the diagnostic and private partial trace.
                        feedback = [Diagnostic(constraint="model_output", status=Status.INVALID,
                            reason="The previous proposal did not finish its JSON envelope within the configured generation capacity",
                            repair="Return one compact complete graph. Omit defaults, reuse equivalent nodes, do not enumerate alternatives. Include the final output and contract. No incomplete graph can execute.")]
                    except (ValidationError, json.JSONDecodeError, CompactPlanError) as exc:
                        metrics["malformed_proposals"] = metrics.get("malformed_proposals", 0) + 1
                        detail = "Return a complete JSON object"
                        constraint = "model_output"
                        if isinstance(exc, CompactPlanError):
                            detail = str(exc)
                        if isinstance(exc, ValidationError):
                            types = {e["type"] for e in exc.errors()}
                            if any(kind.startswith("graph_dependency_") for kind in types):
                                constraint = "dependency_validity"
                            elif "operator_signature" in types:
                                constraint = "operator_signature"
                            detail = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}"
                                               for e in exc.errors(include_input=False, include_url=False)[:12])
                        LOG.warning("analysis_model_schema_rejected error_type=%s", type(exc).__name__)
                        last_diagnostics = [Diagnostic(constraint=constraint, status=Status.INVALID,
                            reason="Proposal violated the typed IR schema: " + detail).model_dump(mode="json")]
                        raw = extractor.last_proposal
                        if isinstance(raw, dict) and raw.get("nodes"):
                            signature = fingerprint([raw.get("nodes"), raw.get("output"), raw.get("contract")])
                            if signature in malformed_graphs:
                                raise BudgetExceeded("Model repeated the same invalid analytical graph after repair feedback",
                                                     code="PLAN_REPAIR_NO_PROGRESS", stage="structured_planning") from exc
                            malformed_graphs.add(signature)
                        if budget.reasoning_calls >= budget.max_reasoning_calls:
                            raise BudgetExceeded("Model did not return a valid typed analytical graph within its call budget",
                                                 code="MODEL_OUTPUT_INVALID", stage="structured_planning") from exc
                        if extractor.last_proposal is not None:
                            previous_plan = extractor.last_proposal
                        feedback = [Diagnostic(constraint=constraint, status=Status.INVALID,
                                               reason="Proposal violated the typed IR schema: " + detail)]
                    finally:
                        if not hasattr(self.provider, "_chat"):
                            elapsed = perf_counter() - call_started
                            budget.model_seconds += elapsed
                            budget.model_metrics.append({"wall_seconds": elapsed})
            if plan is None:
                plan = planning_decision.plan
                if plan is None:
                    # Real provider budgets are consumed at the transport boundary.
                    # Injected providers are counted here for measurable offline tests.
                    if callback:
                        callback("ollama", "running", "Building a schema-grounded analytical plan locally")
                    with budget.stage("structured_planning"):
                        plan = propose_candidate(previous)
                elif mode == "exploratory":
                    plan.mode = mode
            metrics["planner_seconds"] = perf_counter() - planning_start
            from agent.reasoning.graph_builder import merge_identical_nodes
            original_count = len(plan.nodes)
            plan = merge_identical_nodes(plan)
            metrics["reused_operations"] = original_count - len(plan.nodes)
            state.move(S.REQUIREMENTS_EXTRACTED, f"Extracted {len(plan.requirements)} analytical requirements")
            state.move(S.PLAN_GENERATED, f"Built dependency graph with {len(plan.nodes)} operations")
            verification_start = perf_counter()

            def alternative(previous_plan, diagnostics):
                alternative_started = perf_counter()
                try:
                    if callback:
                        callback("candidate_planning", "running", "Repairing analytical operations using deterministic verification diagnostics")
                    with budget.stage("candidate_planning"):
                        return propose_candidate(previous_plan, diagnostics)
                finally:
                    metrics["alternative_planning_seconds"] = metrics.get("alternative_planning_seconds", 0.0) + perf_counter() - alternative_started

            controller = ToTController()
            search = controller.search(plan, schema, budget, question=question, history=history, alternative=alternative)
            plan = search.plan
            alternative_seconds = metrics.get("alternative_planning_seconds", 0.0)
            metrics["planner_seconds"] += alternative_seconds
            metrics.update(verification_seconds=max(0.0, perf_counter() - verification_start - alternative_seconds),
                           tot_branches=search.branches, repair_attempts=search.repairs,
                           candidates=len(search.candidates))
            if not search.report.verified:
                diagnostics = [d.model_dump(mode="json") for d in search.report.failures]
                questions = clarification_questions(search.report)
                if questions:
                    return unresolved_evidence(questions, diagnostics)
                state.move(S.FAILED, "No candidate passed deterministic verification")
                missing_evidence = any(d.category == "SCHEMA_RESOLUTION_FAILURE" and d.status == Status.UNRESOLVED
                    and d.deterministic_repair_possible is False for d in search.report.failures)
                reasons = list(dict.fromkeys(d.reason for d in search.report.failures))
                response = ChatResponse(answer=("The available schema does not establish the required analytical dependency. "
                    if missing_evidence else "Atlas could not verify the analytical plan: ")
                    + "; ".join(reasons[:3]) + ". No query was executed.")
                return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                                         "error": {"code": "SCHEMA_EVIDENCE_INSUFFICIENT" if missing_evidence else "PLAN_VERIFICATION_FAILED",
                                                   "stage": "schema_resolution" if missing_evidence else "analytical_verification", "diagnostics": diagnostics},
                                         "verification": {"status": "INVALID", "diagnostics": diagnostics}})
            state.move(S.PLAN_VERIFIED, "Schema, dependencies, grain and output requirements verified")
            from agent.reasoning.complexity import classify_plan
            metrics["complexity"] = classify_plan(plan)
            LOG.info("analytical_verification plan_sha=%s constraints=%s", plan.fingerprint(),
                     json.dumps([{"constraint": d.constraint, "status": d.status.value, "node": d.node} for d in search.report.diagnostics]))
            # Exact fragments can be reused within a verified DAG. Cross-request
            # fragment artifacts are permission/definition/time scoped and contain no rows.
            from agent.reasoning.graph_builder import extract_fragment
            fragment_context = {"schema": schema_key, "authorization": str(authorization),
                "definitions": [d.model_dump(mode="json") for d in plan.definitions],
                "capabilities": {k: sorted(v.capabilities) for k, v in REGISTRY.items()},
                "time_context": now.isoformat() if re.search(r"\b(now|today|last|current|recent|ago)\b", question, re.I) else now.date().isoformat(),
                "configuration": [mode, "2.1-clauses-budget", MAX_RESULT_ROWS]}
            for node in plan.nodes:
                fragment = extract_fragment(plan, node.id, **fragment_context)
                fragment_key = fingerprint([fragment.context_fingerprint, [n.model_dump(mode="json") for n in fragment.nodes]])
                cached_fragment = self.fragments.get(fragment_key)
                if cached_fragment:
                    cached_fragment.reuse(**fragment_context)
                    metrics["fragment_cache_hits"] = metrics.get("fragment_cache_hits", 0) + 1
                else:
                    self.fragments.put(fragment_key, fragment)
            compilation_start = perf_counter()
            budget.check()
            sources = [n.source for n in plan.nodes if n.source]
            backend = sources[0].kind
            import config
            artifact_key = fingerprint([key, plan.fingerprint(), config.OLLAMA_SQL_MODEL, config.ATLAS_SQL_GENERATION_ENABLED])
            artifact = self.compilations.get(artifact_key)
            generate_sql = artifact is None and backend == "sql" and config.ATLAS_SQL_GENERATION_ENABLED and hasattr(self.provider, "generate_sql")
            try:
                with budget.stage("sql_compilation" if backend == "sql" else "dataframe_compilation"):
                    if artifact is None:
                        if backend == "sql":
                            connector = connectors[sources[0].source_id]
                            artifact = SQLCompiler().compile(plan, schema, parameter_style=getattr(connector, "parameter_style", "named"),
                                                             question=question, history=history)
                        else:
                            artifact = DataFrameCompiler().compile(plan, schema, question=question, history=history)
                    else:
                        metrics["cache_hits"] += 1
            except CapabilityError as exc:
                # A fallback is a proposal only. Unsupported equivalence is never approved.
                if (backend == "sql" and ATLAS_SQL_FALLBACK_MAX_CALLS > 0
                        and budget.sql_calls < min(ATLAS_SQL_FALLBACK_MAX_CALLS, budget.max_sql_calls)
                        and hasattr(self.provider, "generate_sql")):
                    if not hasattr(self.provider, "_chat"):
                        budget.consume("sql")
                    self.provider.generate_sql(
                        "Return one read-only parameterized SQLQuery JSON for this verified IR. Never change its semantics.",
                        json.dumps({"plan": plan.model_dump(mode="json"), "dialect": schema["sql"]["databases"][sources[0].source_id].get("dialect")}))
                state.move(S.FAILED, "The backend cannot compile this verified operation")
                response = ChatResponse(answer="The verified analysis uses an operation this backend cannot compile. No query was executed.")
                return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                    "error": {"code": "SQL_COMPILATION_FAILED", "stage": "sql_compilation", "error_type": type(exc).__name__},
                    "verification": {"status": "UNRESOLVED"}})
            metrics["compilation_seconds"] = perf_counter() - compilation_start
            if generate_sql:
                from agent.compilation.model_sql import generate_verified_sql
                artifact, sql_failures = generate_verified_sql(self.provider, plan, schema, artifact, budget, callback=callback)
                metrics["sql_repair_attempts"] = len(sql_failures)
                metrics["sql_generation_strategy"] = artifact.generation
            if backend == "sql":
                metrics.setdefault("sql_generation_strategy", artifact.generation)
            state.move(S.COMPILATION_COMPLETED, "Compiled verified operations deterministically")
            verification_start = perf_counter()
            with budget.stage("compiled_query_verification"):
                if backend == "sql":
                    verify_sql_artifact(artifact, plan, schema, question=question, history=history)
                else:
                    verify_dataframe_artifact(artifact, plan, schema, question=question, history=history)
            metrics["verification_seconds"] += perf_counter() - verification_start
            if not schema.get("allow_inferred_metrics"):
                self.compilations.put(artifact_key, artifact)
            state.move(S.QUERY_VERIFIED, "Compiled operation structure matches the verified graph")
            if not schema.get("allow_inferred_metrics"):
                self.cache.put(key, plan)
            budget.check()
            state.move(S.EXECUTING, "Executing verified analytical operations locally")
            execution_start = perf_counter()
            from agent.runtime.result_store import ResultStore
            from agent.verification.plan_verifier import verify_plan
            _, result_context = verify_plan(plan, schema, question, history)
            output_node = next(n for n in plan.nodes if n.id == plan.output)
            order_columns = {o.expression.name for o in output_node.order_by if o.expression.kind == "column"}
            ordered = any(set(key) <= order_columns for key in result_context.shapes[plan.output].keys)
            sink = lambda batches: ResultStore().materialize(batches, owner=authorization, scope=scope, plan=plan, stable_order=ordered)
            with budget.stage("sql_execution" if backend == "sql" else "dataframe_execution"):
                if backend == "sql":
                    connector = connectors[artifact.query.database_id]
                    db_schema = schema["sql"]["databases"][artifact.query.database_id]
                    record_query(question, artifact.query.sql, stage="executing", dialect=artifact.dialect,
                                 database_id=artifact.query.database_id)
                    try:
                        result = SQLExecutor(connector).execute(artifact.query, schema=db_schema, result_sink=sink)
                    except Exception:
                        record_query(question, artifact.query.sql, stage="execution_failed", dialect=artifact.dialect,
                                     database_id=artifact.query.database_id, error="Verified execution failed; no automatic semantic reinterpretation")
                        raise
                else:
                    result = DataFrameCompiler().execute(artifact, sheets, schema, question=question, history=history, budget=budget, result_sink=sink)
            metrics["execution_seconds"] = perf_counter() - execution_start
            budget.check()
            verification_start = perf_counter()
            with budget.stage("result_verification"):
                result = verify_result(plan, result)
            from agent.reasoning.temporal_policy import recorded_period_policy
            temporal_policy = recorded_period_policy(plan, schema, question)
            if temporal_policy:
                result["limitations"].append("Comparison scope: the latest recorded calendar " + temporal_policy.unit + ".")
                if temporal_policy.adjacent:
                    result["limitations"].append("Changes require comparable values in consecutive recorded calendar periods.")
            from agent.reasoning.calendar_comparison import calendar_change
            calendar_policy = calendar_change(schema, question)
            if calendar_policy:
                result["assumptions"].append(calendar_policy.disclosure)
                result["limitations"].append(calendar_policy.disclosure)
            if ordering_summary:
                result["limitations"].append(ordering_summary)
                result["assumptions"].append(ordering_summary)
            result["analysis_audit"] = {"constraints": [d.model_dump(mode="json") for d in search.report.diagnostics],
                                        "candidates": search.candidates}
            metrics["verification_seconds"] += perf_counter() - verification_start
            state.move(S.RESULT_VERIFIED, "Returned fields, types and grouping contract verified")
            state.move(S.COMPLETED, "Verified analysis complete")
            return finish(plan, result)
        except ClauseAssociationError as exc:
            state.move(S.FAILED, "The model did not account for every question clause")
            response = ChatResponse(answer="The model did not account for every part of the request after bounded repair. No query was executed.")
            diagnostics = [d.model_dump(mode="json") for d in exc.diagnostics]
            return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                "error": {"code": "CLAUSE_COVERAGE_INCOMPLETE", "stage": "structured_planning", "diagnostics": diagnostics},
                "verification": {"status": "INVALID", "diagnostics": diagnostics}})
        except BudgetExceeded as exc:
            state.move(S.FAILED, "Analysis resource budget exhausted")
            response = ChatResponse(answer="The analysis stopped before producing a fully verified result: " + str(exc) + ". No partial result was returned.")
            return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                                     "error": {"code": exc.code, "stage": exc.stage or budget.failure_stage or budget.current_stage,
                                               "remaining_budget": budget.remaining if budget.timeout_seconds is not None else None, "diagnostics": last_diagnostics},
                                     "verification": {"status": "UNRESOLVED", "diagnostics": last_diagnostics}})
        except (ValueError, TypeError) as exc:
            # Model validation errors are safe structured failures; never expose raw output.
            state.move(S.FAILED, "Analysis failed validation")
            # Validation exceptions can embed model JSON or filter values.
            # Operational logs record type/stage; private audit evidence is
            # stored separately and is excluded from the public API response.
            LOG.warning("analysis_validation_failed error_type=%s stage=%s",
                        type(exc).__name__, budget.failure_stage or budget.current_stage)
            if type(exc).__name__ in {"SchemaChangedError", "DataFrameSchemaChangedError"}:
                self.cache.clear(); self.compilations.clear(); self.fragments.clear()
            from agent.llm_provider import ModelContextExceeded
            code = "MODEL_CONTEXT_CAPACITY" if isinstance(exc, ModelContextExceeded) else "MODEL_OUTPUT_LIMIT" if isinstance(exc, ModelOutputTruncated) else "ANALYSIS_VALIDATION_FAILED"
            response = ChatResponse(answer=(str(exc) if isinstance(exc, (ModelContextExceeded, ModelOutputTruncated)) else
                "The source schema changed during analysis. Refresh metadata and retry the analysis."
                if type(exc).__name__ in {"SchemaChangedError", "DataFrameSchemaChangedError"} else
                "Atlas could not validate its analytical plan or returned data. No verified result is available."))
            return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                                     "error": {"code": code, "stage": budget.failure_stage or budget.current_stage, "error_type": type(exc).__name__},
                                     "analysis_audit": {"partial_model_output": getattr(exc, "partial_output", None),
                                                        "capacity": getattr(exc, "diagnostics", None)},
                                     "verification": {"status": "INVALID", "error_type": type(exc).__name__}})
        except Exception as exc:
            from agent.cancellation import CancelledGeneration
            if isinstance(exc, CancelledGeneration):
                raise
            state.move(S.FAILED, "Analysis could not complete")
            LOG.warning("analysis_runtime_failed error_type=%s", type(exc).__name__)
            import traceback
            # Stack locations identify the root cause without copying literal
            # credentials/data from source lines or driver exception strings.
            failure_stack = [{"file": frame.filename, "line": frame.lineno, "function": frame.name}
                             for frame in traceback.extract_tb(exc.__traceback__)]
            response = ChatResponse(answer="The analysis could not complete because a local model or data source failed. Check the connection and retry.")
            return finish(response, {"rows": [], "row_count": 0, "answer": response.answer,
                                     "error": {"code": "MODEL_OR_SOURCE_FAILURE", "stage": budget.failure_stage or budget.current_stage, "error_type": type(exc).__name__},
                                     "analysis_audit": {"failure_stack": failure_stack},
                                     "verification": {"status": "UNRESOLVED", "error_type": type(exc).__name__}})
        finally:
            active_budget.reset(token)
