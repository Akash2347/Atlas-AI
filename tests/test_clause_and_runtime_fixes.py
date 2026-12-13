"""Clause provenance, schema-driven record planning, deadlines and owned model I/O."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import threading
import time

import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    excel_schema,
    frame_sources,
    grouped,
    plan,
    source,
    sql_schema,
)

from agent.cancellation import cancellation_scope, CancelledGeneration
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    literal,
    NamedExpression,
    Node,
)
from agent.reasoning.clause_coverage import (
    clause_diagnostics,
    ClauseAssociationError,
    decompose_question,
    migrate_legacy_associations,
)
from agent.reasoning.deterministic_planner import resolve_deterministic
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.requirements import deterministic_plan, RequirementExtractor
from agent.runtime.execution_budget import (
    active_budget,
    BudgetExceeded,
    ExecutionBudget,
)
from agent.verification.compiled_query_verifier import verify_sql_artifact
from agent.verification.plan_verifier import verify_plan


def proposal(question, evidence="A paraphrased analytical summary"):
    p = grouped()
    p.version = "2.1"
    p.question_clauses = decompose_question(question)
    for r in p.requirements:
        r.evidence = evidence
        r.source_clause_ids = [c.id for c in p.question_clauses]
    return p


class Replies:
    def __init__(self, *plans):
        self.plans = iter(plans)
        self.calls = []
    def generate_analysis(self, system, context, schema):
        self.calls.append((system, json.loads(context), schema))
        p = next(self.plans)
        return p.model_dump_json() if hasattr(p, "model_dump_json") else p


@pytest.mark.parametrize("evidence", ["Summarize categories and totals", "Analyze readings"])
def test_paraphrased_and_exact_evidence_have_identical_coverage(evidence):
    q = "Analyze readings"
    p = RequirementExtractor(Replies(proposal(q, evidence))).propose(q, sql_schema())
    assert verify_plan(p, sql_schema(), q)[0].verified
    assert p.requirements[0].id.startswith("req_")
    assert p.requirements[0].source_clause_ids == [decompose_question(q)[0].id]


def test_clause_ids_stable_distinct_namespaces_and_quoted_separators():
    clauses = decompose_question('Compare "a;b"; count rows\ncount rows')
    assert len(clauses) == 3
    assert clauses[1].id != clauses[2].id
    assert clauses == decompose_question('Compare "a;b"; count rows\ncount rows')
    assert all(c.id.startswith("clause_") for c in clauses)
    assert len(decompose_question("Don't split this into clauses")) == 1
    assert len(decompose_question("Show customers' records; count records")) == 2
    assert len(decompose_question('Compare "a\\\";b"; count rows')) == 2


def test_many_requirements_can_address_one_clause_and_remap_all_graph_references():
    q = "Analyze readings"
    p = proposal(q)
    second = copy.deepcopy(p.requirements[0]); second.id = "dimension_req"; second.kind = "dimension"; second.outputs = ["bucket"]
    p.requirements.append(second)
    p.nodes[-1].requirements.append(second.id)
    p.nodes[-1].expressions[0].requirements = [second.id]
    p.contract.fields[0].requirements = [second.id]
    result = RequirementExtractor(Replies(p)).propose(q, sql_schema())
    ids = {r.id for r in result.requirements}
    assert len(ids) == 2 and all(r.startswith("req_") for r in ids)
    assert all(r.source_clause_ids == [result.question_clauses[0].id] for r in result.requirements)
    assert set(result.nodes[-1].requirements) == ids
    assert result.contract.fields[0].requirements == result.nodes[-1].expressions[0].requirements
    assert verify_plan(result, sql_schema(), q)[0].verified


def test_one_requirement_can_address_multiple_clauses_without_quoting():
    q = "Summarize readings; include record counts"
    p = RequirementExtractor(Replies(proposal(q))).propose(q, sql_schema())
    assert len(p.requirements[0].source_clause_ids) == 2
    assert verify_plan(p, sql_schema(), q)[0].verified


@pytest.mark.parametrize("fault", ["missing", "unknown", "requirement_id"])
def test_incomplete_associations_return_structured_diagnostics(fault):
    q = "Summarize readings; include record counts"
    p = proposal(q)
    p.requirements[0].source_clause_ids = [p.question_clauses[0].id]
    if fault == "unknown":
        p.requirements[0].source_clause_ids.append("clause_ffffffffffffffff")
    elif fault == "requirement_id":
        p.requirements[0].source_clause_ids.append(p.requirements[0].id)
    with pytest.raises(ClauseAssociationError) as raised:
        RequirementExtractor(Replies(p)).propose(q, sql_schema())
    assert any(d.clause_id == p.question_clauses[1].id for d in raised.value.diagnostics)
    assert all(d.constraint == "clause_coverage" for d in raised.value.diagnostics)


def test_clause_ids_do_not_authorize_an_invalid_graph(connector):
    q = "Analyze readings"
    p = proposal(q)
    p.nodes[-1].requirements = ["unknown_requirement"]
    provider = Replies(p, p)
    _, result, _ = ReasoningEngine(provider).run(q, sql_schema(), {"synth": connector}, {})
    assert result["rows"] == []
    assert result["verification"]["status"] == "INVALID"
    assert result["error"]["code"] == "PLAN_VERIFICATION_FAILED"


def test_missing_association_gets_targeted_repair_then_full_verification(connector):
    q = "Summarize readings; include record counts"
    bad, good = proposal(q), proposal(q)
    bad.requirements[0].source_clause_ids.pop()
    provider = Replies(bad, good)
    _, result, metrics = ReasoningEngine(provider).run(q, sql_schema(), {"synth": connector}, {})
    assert metrics["model_calls"] == 2 and result["verification"]["status"] == "VERIFIED"
    assert "previous_plan" in provider.calls[1][1]
    assert any(d["clause_id"] == good.question_clauses[1].id for d in provider.calls[1][1]["repair_diagnostics"])


def test_legacy_provenance_migrates_only_when_safely_recoverable():
    old = grouped()
    single = migrate_legacy_associations(old, "Analyze readings")
    assert single.version == "2.1" and not clause_diagnostics(single, "Analyze readings")
    multiple = migrate_legacy_associations(old, "Analyze readings; count the records")
    assert clause_diagnostics(multiple, "Analyze readings; count the records")
    from agent.reasoning.ambiguity_resolver import PendingAnalysis
    state = PendingAnalysis("Analyze readings", "schema", [], old, ["definition?"], "owned")
    assert PendingAnalysis.from_dict(state.to_dict()).plan.version == "2.0"


def test_unrepaired_missing_clause_is_a_terminal_planning_error():
    question = "Summarize readings; include record counts"
    bad = proposal(question)
    bad.requirements[0].source_clause_ids.pop()
    budget = ExecutionBudget(max_reasoning_calls=1)
    token = active_budget.set(budget)
    try:
        _, result, metrics = ReasoningEngine(Replies(bad)).run(question, sql_schema(), {}, {})
    finally:
        active_budget.reset(token)
    assert result["error"]["code"] == "CLAUSE_COVERAGE_INCOMPLETE"
    assert result["error"]["stage"] == "structured_planning"
    assert any(d["clause_text"] == "include record counts" for d in result["error"]["diagnostics"])
    assert metrics["model_calls"] == 1 and result["rows"] == []


def test_a_slow_incomplete_proposal_does_not_trigger_an_unaffordable_retry(monkeypatch):
    # Explicit caller deadline remains supported for compatibility; application
    # requests no longer create an overall cutoff by default.
    monkeypatch.setattr(ExecutionBudget, "configured", classmethod(lambda cls: ExecutionBudget(timeout_seconds=120)))
    q = "Summarize readings; include record counts"
    p = proposal(q); p.requirements[0].source_clause_ids.pop()
    class Slow:
        calls = 0
        def generate_analysis(self, *args):
            self.calls += 1
            active_budget.get().started -= 100
            return p.model_dump_json()
    provider = Slow()
    _, result, metrics = ReasoningEngine(provider).run(q, sql_schema(), {}, {})
    assert provider.calls == 1 and metrics["model_calls"] == 1
    assert result["error"]["code"] == "REPAIR_BUDGET_INSUFFICIENT"
    assert result["error"]["diagnostics"] and result["rows"] == []


def test_deadline_is_absolute_and_stages_are_not_charged_twice(monkeypatch):
    import agent.runtime.execution_budget as module
    now = [10.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    monkeypatch.setattr(module, "perf_counter", lambda: now[0])
    budget = ExecutionBudget(started=10, timeout_seconds=120)
    with budget.stage("schema_discovery"):
        now[0] += 1
    with budget.stage("analytical_verification"):
        now[0] += 0.024
    assert budget.deadline == 130
    assert budget.remaining == pytest.approx(118.976)
    assert budget.model_deadline == 120
    assert budget.stages["schema_discovery"] == 1
    now[0] = 130
    with pytest.raises(BudgetExceeded):
        budget.check()


@pytest.mark.parametrize("table", ["RestaurantSales", "NovelLedger", "Alpha_Beta"])
@pytest.mark.parametrize("dialect", ["mysql", "mssql"])
def test_schema_driven_first_n_compiles_with_explicit_limit_and_verified_key(table, dialect):
    columns = {"row_key": {"type": "integer", "pk": True, "nullable": False}, "value": {"type": "real"}}
    schema = {"sql": {"databases": {"dynamic": {"dialect": dialect, "tables": {table: {"columns": columns}}}}}}
    from agent.reasoning.deterministic_planner import words
    subject = " ".join(words(table))
    q = f"Show me the first 10 records from the {subject} data."
    decision = resolve_deterministic(q, schema)
    assert decision.plan is not None and decision.ordering_summary
    assert decision.plan.nodes[-1].limit == 10
    assert decision.plan.nodes[-1].order_by[0].expression.name == "row_key"
    artifact = SQLCompiler().compile(decision.plan, schema, question=q)
    assert verify_sql_artifact(artifact, decision.plan, schema, question=q)


def test_database_total_count_is_ambiguous_with_multiple_tables_and_never_calls_model():
    _, result, metrics = ReasoningEngine(object()).run("How many total records are in the database?", sql_schema(), {}, {})
    assert result["error"]["code"] == "SOURCE_UNRESOLVED" and metrics["model_calls"] == 0
    assert not result.get("clarification")
    assert result["rows"] == []


def test_database_total_count_on_one_discovered_table_avoids_model(connector):
    schema = sql_schema(); del schema["sql"]["databases"]["synth"]["tables"]["Groups"]
    # Compile/verify without executing against a deliberately different schema.
    p = resolve_deterministic("How many total records are in the database?", schema).plan
    assert p and verify_plan(p, schema, "How many total records are in the database?")[0].verified
    assert all(n.limit is None for n in p.nodes)


def test_first_without_ordering_evidence_is_disclosed_and_unbounded_listing_has_no_ir_limit():
    schema = {"excel": {"Unseen.csv::CSV": {"columns": {"value": "int64"}}}}
    decision = resolve_deterministic("show first 10 rows from Unseen", schema)
    assert decision.plan.nodes[-1].order_by == [] and "no guaranteed order" in decision.ordering_summary
    p = deterministic_plan("show records from Unseen", schema)
    assert p and all(n.limit is None for n in p.nodes)
    unresolved = resolve_deterministic("show records from entirely_unknown", schema)
    assert unresolved.unresolved_source and unresolved.requires_schema_refresh and not unresolved.questions
    assert deterministic_plan("show records from Unseen.csv", schema) is not None


def test_explicit_order_directions_and_last_selection_preserved():
    decision = resolve_deterministic("show the last 2 records from Observations ordered by id ascending", sql_schema())
    assert decision.plan
    a = SQLCompiler().compile(decision.plan, sql_schema())
    assert verify_sql_artifact(a, decision.plan, sql_schema())
    assert decision.plan.nodes[1].order_by[0].descending is True
    assert decision.plan.nodes[-1].order_by[0].descending is False


def test_complex_filters_fall_back_to_full_reasoning(connector):
    q = "Show records from Observations where recorded is after 2025-01-02"
    assert resolve_deterministic(q, sql_schema()).plan is None
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=Expression(kind="binary", op="gt", args=[col("s", "recorded"), literal("2025-01-02")])),
              Node(id="o", kind="output", inputs=["f"], expressions=[NamedExpression(name="id", expression=col("f", "id"))])], [("id", "integer")])
    provider = Replies(associated_model_json(p, json.dumps({"clauses": [c.model_dump() for c in decompose_question(q)]})))
    _, result, metrics = ReasoningEngine(provider).run(q, sql_schema(), {"synth": connector}, {})
    assert metrics["model_calls"] == 1
    assert result["rows"] == [{"id": 2}, {"id": 3}, {"id": 4}]


def test_contextual_record_requests_do_not_discard_previous_filters():
    history = [{"role": "user", "content": "Only consider records after the specified date"}]
    assert resolve_deterministic("show the first 10 records", sql_schema(), history).strategy == "model"
    assert resolve_deterministic("count records from each table", sql_schema()).strategy == "model"


class AsyncModel:
    def __init__(self, delay=0, failure=None):
        self.delay, self.failure = delay, failure
        self.calls, self.closed, self.transport_closed = [], False, False
        self.active, self.peak = 0, 0
        self.started = threading.Event()
        self.release = None
    def factory(self, **kwargs):
        owner = self
        class Transport:
            async def aclose(self):
                owner.transport_closed = True
        class Client:
            _client = Transport()
            async def chat(self, **values):
                owner.calls.append(values)
                async def chunks():
                    owner.active += 1; owner.peak = max(owner.peak, owner.active)
                    owner.started.set()
                    try:
                        while owner.release is not None and not owner.release.is_set():
                            await asyncio.sleep(0.005)
                        await asyncio.sleep(owner.delay)
                        if owner.failure:
                            raise owner.failure
                        yield {"message": {"content": "{}"}, "done_reason": "stop", "prompt_eval_count": 9, "eval_count": 2,
                               "load_duration": 1000000, "prompt_eval_duration": 2000000, "eval_duration": 3000000, "total_duration": 6000000}
                    finally:
                        owner.closed = True; owner.active -= 1
                return chunks()
        return Client()


def async_provider(model):
    from agent.llm_provider import LLMProvider
    p = object.__new__(LLMProvider)
    p.model, p.support_model = "sql", "reasoning"
    p._async_client_factory = model.factory
    return p


def test_canonical_schema_forwarding_and_model_component_metrics():
    model = AsyncModel()
    p = async_provider(model)
    budget = ExecutionBudget(timeout_seconds=2, execution_reserve_seconds=0)
    token = active_budget.set(budget)
    try:
        assert p.generate_analysis("system", "request", AnalyticalPlan.model_json_schema()) == "{}"
    finally:
        active_budget.reset(token)
    assert model.calls[0]["format"] == AnalyticalPlan.model_json_schema()
    assert model.calls[0]["options"]["temperature"] == 0
    assert model.calls[0]["keep_alive"] != "0"
    assert budget.reasoning_calls == 1 and budget.prompt_tokens == 9
    assert {"model_loading", "model_prompt_evaluation", "model_token_generation"} <= budget.stages.keys()
    assert model.closed and model.transport_closed


def test_slow_model_is_cancelled_at_deadline_with_no_pending_generation():
    model = AsyncModel(delay=10)
    p = async_provider(model)
    schema = AnalyticalPlan.model_json_schema()
    token = active_budget.set(ExecutionBudget(timeout_seconds=0.2, execution_reserve_seconds=0))
    started = time.monotonic()
    try:
        with pytest.raises(BudgetExceeded) as exc:
            p.generate_analysis("system", "request", schema)
        assert exc.value.code == "MODEL_DEADLINE"
    finally:
        active_budget.reset(token)
    assert time.monotonic() - started < 1.5
    assert model.closed and model.transport_closed and model.active == 0


def test_cancellation_interrupts_a_model_wait_and_releases_the_gate():
    model = AsyncModel(delay=10)
    p = async_provider(model)
    event = threading.Event()
    schema = AnalyticalPlan.model_json_schema()
    def cancel_inflight():
        model.started.wait(2)
        event.set()
    cancellation = threading.Thread(target=cancel_inflight)
    cancellation.start()
    try:
        with cancellation_scope(event), pytest.raises(CancelledGeneration):
            p.generate_analysis("system", "request", schema)
    finally:
        cancellation.join(1)
    assert model.started.is_set()
    assert model.closed and model.transport_closed and model.active == 0
    assert async_provider(AsyncModel()).generate_analysis("system", "request", AnalyticalPlan.model_json_schema()) == "{}"


def test_concurrent_requests_have_independent_budgets_and_bounded_model_work():
    model = AsyncModel(delay=0.05)
    p = async_provider(model)
    def run(_):
        budget = ExecutionBudget(timeout_seconds=2, execution_reserve_seconds=0)
        token = active_budget.set(budget)
        try:
            p.generate_analysis("system", "request", AnalyticalPlan.model_json_schema())
            return budget.reasoning_calls, len(budget.model_metrics)
        finally:
            active_budget.reset(token)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, range(2))) == [(1, 1), (1, 1)]
    assert model.peak == 1 and model.active == 0


def test_model_failure_is_terminal_and_does_not_leak_private_error_contents():
    model = AsyncModel(failure=RuntimeError("PRIVATE connection detail"))
    _, result, metrics = ReasoningEngine(async_provider(model)).run("Analyze readings", sql_schema(), {}, {})
    assert result["error"]["code"] == "MODEL_OR_SOURCE_FAILURE"
    assert metrics["model_calls"] == 1 and model.closed and model.transport_closed
    assert "PRIVATE" not in json.dumps(result)


def test_context_selection_keeps_complete_fk_components_and_uncertain_sources():
    from agent.reasoning.planning_context import select_planning_schema
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Unrelated"] = {"columns": {"field": {"type": "text"}}}
    selected = select_planning_schema("Analyze Observations", schema)
    assert set(selected["sql"]["databases"]["synth"]["tables"]) == {"Observations", "Groups"}
    assert selected["sql"]["databases"]["synth"]["relationships"] == schema["sql"]["databases"]["synth"]["relationships"]
    assert select_planning_schema("Analyze all available sources", schema) is schema


def test_expired_data_dependent_key_assumptions_invalidate_cached_plans():
    engine = ReasoningEngine(object())
    schema = excel_schema()
    frames = frame_sources()
    q = "show first 2 records from Observations"
    _, first, metrics = engine.run(q, schema, {}, frames)
    assert first["verification"]["status"] == "VERIFIED"
    assert metrics["model_calls"] == 0
    frames["Observations"].loc[1, "id"] = frames["Observations"].loc[0, "id"]
    _, failed, _ = engine.run(q, schema, {}, frames)
    assert failed["verification"]["error_type"] == "DataFrameSchemaChangedError"
    assert len(engine.cache._items) == 0 and len(engine.compilations._items) == 0


def test_first_n_and_all_records_execute_on_pandas_without_an_invented_limit():
    engine = ReasoningEngine(object())
    schema, frames = excel_schema(), frame_sources()
    _, selected, metrics = engine.run("Show me the first 2 records from the observations data.", schema, {}, frames)
    assert [r["id"] for r in selected["rows"]] == [1, 2]
    assert metrics["model_calls"] == 0
    p, all_rows, _ = engine.run("Show records from Observations", schema, {}, frames)
    assert len(all_rows["rows"]) == 4 and all(n.limit is None for n in p.nodes)


def test_schema_changes_invalidate_the_fast_plan_cache(connector):
    engine = ReasoningEngine(object())
    schema = sql_schema()
    _, _, cold = engine.run("count rows in Observations", schema, {"synth": connector}, {})
    _, _, warm = engine.run("count rows in Observations", schema, {"synth": connector}, {})
    assert cold["cache_hits"] == 0 and warm["cache_hits"] == 2
    changed = copy.deepcopy(schema)
    changed["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = "text"
    _, failure, metrics = engine.run("count rows in Observations", changed, {"synth": connector}, {})
    assert metrics["cache_hits"] == 0
    assert failure["verification"]["error_type"] == "SchemaChangedError"


def test_unavailable_unique_metadata_does_not_break_count_but_cannot_prove_ordering():
    schema = sql_schema()
    table = schema["sql"]["databases"]["synth"]["tables"]["Observations"]
    table["unique_constraints"] = None
    table["unique_constraints_status"] = "unavailable"
    p = deterministic_plan("count rows in Observations", schema)
    assert verify_plan(p, schema, "count rows in Observations")[0].verified
    for column in table["columns"].values():
        column["primary_key"] = False
    decision = resolve_deterministic("show first 10 records from Observations", schema)
    assert decision.plan.nodes[-1].order_by == [] and "no guaranteed order" in decision.ordering_summary


def test_filtered_unique_keys_are_not_global_ordering_evidence():
    schema = sql_schema()
    table = schema["sql"]["databases"]["synth"]["tables"]["Observations"]
    table["columns"]["id"]["primary_key"] = False
    table["unique_constraints"] = [{"column_names": ["id"], "is_filtered": True}]
    decision = resolve_deterministic("show first 10 records from Observations", schema)
    assert decision.plan.nodes[-1].order_by == [] and "no guaranteed order" in decision.ordering_summary


def test_oversized_context_is_rejected_before_inference_and_without_trimming():
    from agent.llm_provider import ModelContextExceeded
    model = AsyncModel()
    with pytest.raises(ModelContextExceeded):
        async_provider(model).generate_analysis("x" * 100000, "request", AnalyticalPlan.model_json_schema())
    assert model.calls == []


def test_truncated_structured_output_is_not_accepted_as_a_partial_plan():
    from agent.llm_provider import ModelOutputTruncated
    model = AsyncModel()
    original = model.factory
    def factory(**options):
        client = original(**options)
        async def chat(**values):
            model.calls.append(values)
            async def chunks():
                try:
                    yield {"message": {"content": '{"nodes":['}, "done_reason": "length"}
                finally:
                    model.closed = True
            return chunks()
        client.chat = chat
        return client
    model.factory = factory
    with pytest.raises(ModelOutputTruncated):
        async_provider(model).generate_analysis("system", "request", AnalyticalPlan.model_json_schema())
    assert model.closed and model.transport_closed and len(model.calls) == 1


def test_queued_request_deadline_does_not_dispatch_a_second_generation():
    model = AsyncModel(delay=0.2)
    model.release = threading.Event()
    p = async_provider(model)
    schema = AnalyticalPlan.model_json_schema()
    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(p.generate_analysis, "system", "request", schema)
        try:
            ready = model.started.wait(1)
            if not ready and running.done():
                running.result()  # Surface startup errors instead of hiding them behind a wait assertion.
            assert ready and model.active == 1
            budget = ExecutionBudget(timeout_seconds=0.05, execution_reserve_seconds=0, min_model_seconds=0)
            token = active_budget.set(budget)
            try:
                with pytest.raises(BudgetExceeded):
                    p.generate_analysis("system", "queued request", schema)
            finally:
                active_budget.reset(token)
            assert budget.reasoning_calls == 0
            assert budget.stages["model_queue"] > 0
        finally:
            model.release.set()
        assert running.result(timeout=1) == "{}"
    assert len(model.calls) == 1 and model.active == 0
