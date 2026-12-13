"""Compact proposals retain canonical verification and execution semantics."""
import asyncio
import json

import pytest
from test_atlas_v2 import grouped, sql_schema
from test_clause_and_runtime_fixes import async_provider, AsyncModel

from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    NamedExpression,
    Node,
)
from agent.reasoning.clause_coverage import decompose_question
from agent.reasoning.planning_wire import (
    compact_expression,
    compact_plan,
    CompactPlanError,
    expand_expression,
    expand_plan,
    PATCH_VERSION,
    proposal_schema,
    VERSION,
)
from agent.reasoning.requirements import source_catalog
from agent.runtime.execution_budget import (
    active_budget,
    BudgetExceeded,
    ExecutionBudget,
)
from agent.verification.plan_verifier import verify_plan


def source_refs(schema):
    return {f"s{i}": source.model_dump(mode="json") for i, (source, _) in enumerate(sorted(source_catalog(schema), key=lambda entry: entry[0].model_dump_json()))}


@pytest.mark.parametrize("expression", [
    ["n1", "name.with.dots and spaces"], ["sum", ["n1", "x"]], ["count"],
    ["avg", ["n1", "x"]], ["and", ["gt", ["n1", "a"], 0], ["lt", ["n1", "b"], 4]],
    {"kind": "literal", "value": "n1.literal"}, None, False,
])
def test_compact_expressions_round_trip_without_identifier_guessing(expression):
    canonical = Expression.model_validate(expand_expression(expression))
    assert Expression.model_validate(expand_expression(compact_expression(canonical))) == canonical


def test_compact_decisions_materialize_canonical_grouping_and_same_sql():
    p, schema = grouped(), sql_schema()
    # The compact wire uses the canonical reserved node namespace.
    payload = p.model_dump(mode="json")
    for node in payload["nodes"]:
        node["id"] = {"s": "n1", "a": "n2"}[node["id"]]
        node["inputs"] = [{"s": "n1", "a": "n2"}[key] for key in node["inputs"]]
        for named in node["expressions"]:
            for value in [named["expression"], *named["expression"].get("args", [])]:
                if value.get("ref"): value["ref"] = {"s": "n1", "a": "n2"}[value["ref"]]
    payload["output"] = "n2"
    p = AnalyticalPlan.model_validate(payload)
    refs, clauses = source_refs(schema), [c.model_dump() for c in decompose_question("Analyze readings")]
    p.requirements[0].source_clause_ids = [clauses[0]["id"]]
    wire = compact_plan(p, refs)
    assert "grain" not in wire["nodes"][1] and "dtype" not in wire["contract"]["fields"][0]
    result = expand_plan(wire, refs, clauses)
    assert result["nodes"][1]["grain"] == ["bucket"]
    # Type inference is tested through the extractor after integration. The codec
    # alone does not claim types it has not checked against live schema.
    for actual, original in zip(result["contract"]["fields"], p.contract.fields): actual["dtype"] = original.dtype
    decoded = AnalyticalPlan.model_validate(result)
    assert verify_plan(decoded, schema)[0].verified
    assert SQLCompiler().compile(decoded, schema).query.sql == SQLCompiler().compile(p, schema).query.sql
    assert len(json.dumps(wire)) < len(p.model_dump_json())


def test_targeted_patch_cannot_replace_unaffected_operations():
    p, schema = grouped(), sql_schema()
    patch = {"wire_version": PATCH_VERSION, "nodes": [{"id": "s", "kind": "source", "source": "s0"}]}
    with pytest.raises(CompactPlanError, match="unaffected"):
        expand_plan(patch, source_refs(schema), [], previous=p, repairable={"a"})
    patch["nodes"] = [{"id": "a", "kind": "aggregate", "inputs": ["s"], "group_by": ["bucket"],
        "expressions": {"bucket": {"kind": "column", "ref": "s", "name": "bucket"},
                        "total": ["sum", {"kind": "column", "ref": "s", "name": "reading"}]}}]
    decoded = expand_plan(patch, source_refs(schema), [], previous=p, repairable={"a"})
    assert decoded["nodes"][0] == p.model_dump(mode="json")["nodes"][0]


def test_private_request_diagnostics_do_not_log_prompt(monkeypatch, tmp_path, caplog):
    import config
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("ATLAS_DEBUG_ERRORS", "1")
    model, budget = AsyncModel(), ExecutionBudget()
    token = active_budget.set(budget)
    try:
        async_provider(model).generate_analysis("PRIVATE_SYSTEM", "PRIVATE_QUESTION", {})
    finally:
        active_budget.reset(token)
    trace = json.loads(next((tmp_path / "model_requests").glob("*.json")).read_text())
    assert trace["request"]["messages"][1]["content"] == "PRIVATE_QUESTION"
    metrics = budget.model_metrics[0]
    assert metrics["streaming"] and metrics["first_token_seconds"] is not None
    assert metrics["configured_context"] and metrics["output_token_allowance"]
    assert "PRIVATE_QUESTION" not in caplog.text


def test_timeout_retains_partial_generation_telemetry():
    model = AsyncModel()
    original = model.factory
    def factory(**kwargs):
        client = original(**kwargs)
        async def chat(**values):
            async def chunks():
                try:
                    yield {"message": {"content": '{"nodes":['}}
                    await asyncio.sleep(10)
                finally:
                    model.closed = True
            return chunks()
        client.chat = chat
        return client
    model.factory = factory
    budget = ExecutionBudget(model_operation_timeout_seconds=0.1)
    token = active_budget.set(budget)
    try:
        with pytest.raises(BudgetExceeded): async_provider(model).generate_analysis("system", "request", {})
    finally:
        active_budget.reset(token)
    metric = budget.model_metrics[0]
    assert metric["completion_tokens"] is None and metric["generated_token_estimate"] > 0
    assert metric["received_chunks"] == 1 and metric["first_token_seconds"] is not None
    assert model.closed and model.transport_closed


def fixture_wire(plan, schema, clauses, *, implicit=True):
    """Scripted semantic decisions, shared by tests and the offline benchmark."""
    wire = compact_plan(plan, source_refs(schema))
    for requirement in wire["requirements"]:
        requirement["source_clause_ids"] = [clause["id"] for clause in clauses]
    if not implicit: return wire
    bindings = {node["id"]: node["source"] for node in wire["nodes"] if node["kind"] == "source"}
    wire["nodes"] = [node for node in wire["nodes"] if node["kind"] != "source"]
    def rewrite(value):
        if isinstance(value, list):
            if len(value) == 2 and isinstance(value[0], str) and value[0] in bindings:
                value[0] = bindings[value[0]]
            for child in value: rewrite(child)
        elif isinstance(value, dict):
            if value.get("kind") == "column": value["ref"] = bindings.get(value["ref"], value["ref"])
            for child in value.values(): rewrite(child)
    for node in wire["nodes"]:
        node["inputs"] = [bindings.get(key, key) for key in node["inputs"]]
        if node["kind"] == "join": node.pop("expressions", None)
        elif node["kind"] == "aggregate":
            node["expressions"] = {name: value for name, value in node["expressions"].items()
                if not (name in node["group_by"] and isinstance(value, list) and len(value) == 2 and value[1] == name)}
        rewrite(node)
    if wire["nodes"][-1]["kind"] == "project":
        last = wire["nodes"].pop()
        wire["output"] = last["inputs"][0]
    return wire


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("domain", ["restaurants", "devices"])
@pytest.mark.parametrize("comparison", [False, True])
@pytest.mark.parametrize("implicit", [False, True])
def test_compact_plans_execute_multistage_metrics_and_multiple_comparisons(tmp_path, monkeypatch, backend, domain, comparison, implicit):
    from test_general_analytical_execution import example_case
    from agent.reasoning.engine import ReasoningEngine
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    p, schema, question, connector, frames, expected = example_case(tmp_path, backend, domain, comparison)
    calls = []
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            calls.append(json.loads(request))
            assert grammar["properties"]["wire_version"]["const"] == VERSION
            return json.dumps(fixture_wire(p, schema, calls[-1]["clauses"], implicit=implicit))
        def generate_sql(self, *args, **kwargs):
            return SQLCompiler().compile(p, schema, question=question).query.model_dump_json()
    try:
        selected, result, metrics = ReasoningEngine(Provider()).run(question, schema,
            {connector.connection_id: connector} if connector else {}, frames if backend == "excel" else {})
        assert result["verification"]["status"] == "VERIFIED", result.get("error")
        assert result["rows"] == expected
        assert metrics["reasoning_model_calls"] == 1 and "structured_output_parsing" in metrics["stages"]
        assert all(field.dtype != "unknown" for field in selected.contract.fields)
        assert calls[0]["conversation"] == []
    finally:
        if connector: connector.close()


def test_targeted_repair_sends_only_affected_operations_and_boundary_schema():
    from agent.reasoning.requirements import RequirementExtractor
    from agent.verification.constraint_registry import Diagnostic, Status
    from test_atlas_v2 import source, plan
    question = "Find readings above 8"
    p = plan([source(), Node(id="n2", kind="project", inputs=["s"], expressions=[NamedExpression(name="reading", expression=col("s", "reading"))]),
        Node(id="n3", kind="filter", inputs=["n2"], predicate=Expression(kind="binary", op="gt", args=[col("n2", "missing"), Expression(kind="literal", value=8)])),
        Node(id="n4", kind="output", inputs=["n3"])], [("reading", "number")])
    p.version = "2.1"
    p.question_clauses = decompose_question(question)
    p.requirements[0].source_clause_ids = [c.id for c in p.question_clauses]
    captured = {}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            assert grammar["properties"]["wire_version"]["const"] == PATCH_VERSION
            return json.dumps({"wire_version": PATCH_VERSION, "nodes": [{"id": "n3", "kind": "filter", "inputs": ["n2"],
                "requirements": ["r"], "predicate": ["gt", ["n2", "reading"], 8]}]})
    repaired = RequirementExtractor(Provider()).propose(question, sql_schema(), previous=p,
        diagnostics=[Diagnostic(constraint="schema_reference", node="n3", status=Status.INVALID, reason="missing immediate field")])
    assert verify_plan(repaired, sql_schema(), question)[0].verified
    assert "previous_plan" not in captured
    assert {node["id"] for node in captured["repair_operations"]} == {"n2", "n3", "n4"}
    assert "s" in captured["boundary_schemas"] and "reading" in captured["boundary_schemas"]["s"]["fields"]
    assert repaired.nodes[0] == p.nodes[0]


def test_schema_serialization_cache_is_exact_isolated_and_invalidated():
    from agent.reasoning.requirements import physical_schema, _PHYSICAL_SCHEMAS
    _PHYSICAL_SCHEMAS.clear()
    schema = sql_schema()
    budget = ExecutionBudget()
    token = active_budget.set(budget)
    try:
        first = physical_schema(schema)
        first["sql"]["databases"]["synth"]["tables"].clear()
        second = physical_schema(schema)
        assert len(second["sql"]["databases"]["synth"]["tables"]) == 2
        assert budget.resource_metrics["planning_schema_cache_hits"] == 1
        schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["new"] = {"type": "real"}
        third = physical_schema(schema)
        assert "new" in third["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]
        assert budget.resource_metrics["planning_schema_cache_hits"] == 1
    finally:
        active_budget.reset(token)


def test_compact_stage_budgets_are_separate_and_fit_context(monkeypatch):
    import config
    import agent.llm_provider as module
    monkeypatch.setattr(config, "ATLAS_PLANNING_MAX_TOKENS", 900)
    monkeypatch.setattr(config, "ATLAS_REPAIR_MAX_TOKENS", 400)
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 2048)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 2048)
    for patch, expected in [(False, 900), (True, 400)]:
        model = AsyncModel()
        async_provider(model).generate_analysis("system", "request", proposal_schema(patch=patch))
        assert model.calls[0]["options"]["num_predict"] == expected
        assert model.calls[0]["options"]["num_ctx"] <= 2048
    capacity = module.analysis_context_budget("x" * 3000, "request", max_output_tokens=900)
    assert capacity["reserved_output_tokens"] < 900
    assert capacity["required_tokens"] <= 2048
    insufficient = module.analysis_context_budget("x" * 5000, "request", max_output_tokens=900)
    assert insufficient["reason"] != "fits" and insufficient["required_tokens"] > 2048


def test_compact_repetition_guard_retains_duplicate_join_detection():
    from agent.runtime.structured_output import check_graph_repetition, ModelOutputRepetition
    nodes = [{"id": "n1", "kind": "source", "source": "s0"}]
    for i in range(2, 6):
        nodes.append({"id": f"n{i}", "kind": "aggregate", "inputs": ["n1"],
            "expressions": {f"alias{i}": ["sum", ["n1", "value"]]}})
    with pytest.raises(ModelOutputRepetition):
        check_graph_repetition(json.dumps({"nodes": nodes}), 3)


def test_fresh_grammar_requires_metrics_and_scoped_column_references():
    schema = proposal_schema()
    aggregate = next(branch for branch in schema["$defs"]["Node"]["oneOf"] if branch["properties"]["kind"]["enum"] == ["aggregate"])
    project = next(branch for branch in schema["$defs"]["Node"]["oneOf"] if branch["properties"]["kind"]["enum"] == ["project"])
    assert "expressions" in aggregate["required"] and aggregate["properties"]["expressions"]["minProperties"] == 1
    assert project["properties"]["group_by"]["maxItems"] == 0
    assert "outputs" not in schema["$defs"]["Requirement"]["properties"]
    assert schema["$defs"]["Requirement"]["properties"]["source_clause_ids"]["items"]["type"] == "integer"


def test_full_regeneration_materializes_sources_even_if_prior_plan_had_them():
    schema = sql_schema()
    refs = source_refs(schema)
    reference = next(key for key, value in refs.items() if value["table"] == "Observations")
    q = [clause.model_dump() for clause in decompose_question("Count observations")]
    previous = grouped()
    previous.nodes[0].id = reference
    payload = {"wire_version": VERSION, "requirements": [{"id": "req_1", "kind": "metric", "text": "count", "source_clause_ids": [0]}],
        "nodes": [{"id": "n1", "kind": "aggregate", "inputs": [reference], "requirements": ["req_1"], "expressions": {"count": ["count"]}}],
        "output": "n1", "contract": {"fields": [{"name": "count", "requirements": ["req_1"]}]}}
    decoded = expand_plan(payload, refs, q, previous=previous)
    assert any(node["id"] == reference and node["kind"] == "source" for node in decoded["nodes"])
    assert decoded["requirements"][0]["outputs"] == ["count"]


def test_stream_stall_connection_timeout_and_loading_failure_are_distinct(monkeypatch):
    import config
    import httpx
    monkeypatch.setattr(config, "ATLAS_MODEL_STALL_TIMEOUT_SECONDS", 0.04)
    for model, expected, stage in [
        (AsyncModel(delay=10), "MODEL_STALL", "model_first_token"),
        (AsyncModel(failure=httpx.ConnectTimeout("connection timeout")), "MODEL_CONNECTION_TIMEOUT", "model_connection"),
        (AsyncModel(failure=RuntimeError("llama-server reported out-of-memory during startup")), "MODEL_RESOURCE_EXHAUSTED", "model_loading"),
    ]:
        budget = ExecutionBudget(model_operation_timeout_seconds=2)
        token = active_budget.set(budget)
        try:
            with pytest.raises(BudgetExceeded) as failure:
                async_provider(model).generate_analysis("system", "request", proposal_schema())
            assert failure.value.code == expected and failure.value.stage == stage
        finally:
            active_budget.reset(token)
        assert model.closed and model.transport_closed


def test_context_allocation_reserves_headroom_without_allocating_full_ceiling(monkeypatch):
    import agent.llm_provider as module
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 16384)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    capacity = module.analysis_context_budget("x" * 4000, "request", max_output_tokens=3072)
    assert capacity["input_headroom_tokens"] > 0
    assert capacity["required_tokens"] <= capacity["effective_context_window"] < 16384


def test_compact_window_retains_explicit_frame_and_order_semantics():
    expression = Expression(kind="window", op="avg", args=[col("s0", "reading")], partition_by=[col("s0", "bucket")], frame_start=None, frame_end=None)
    decoded = Expression.model_validate(expand_expression(compact_expression(expression)))
    assert decoded == expression
    assert decoded.frame_end is None and decoded.partition_by[0].ref == "s0"


def test_large_schema_reduction_keeps_relationships_and_discovered_alias_catalog(monkeypatch):
    import config
    import agent.llm_provider as module
    from agent.reasoning.requirements import RequirementExtractor
    from test_reasoning_invariants import large_schema
    schema, captured = large_schema(), {}
    monkeypatch.setattr(config, "ATLAS_PLANNING_MAX_TOKENS", 1024)
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            wire = compact_plan(grouped(), source_refs(schema))
            for requirement in wire["requirements"]: requirement["source_clause_ids"] = [0]
            return json.dumps(wire)
    result = RequirementExtractor(Provider()).propose("Analyze Observations and Groups", schema)
    assert verify_plan(result, schema)[0].verified
    selected = captured["schema"]["sql"]["databases"]["synth"]
    assert set(selected["tables"]) == {"Observations", "Groups"} and len(selected["relationships"]) == 1
    assert len(captured["source_candidates"]["sql"]["synth"]) == 24


def test_missing_physical_dependency_expands_compact_context(monkeypatch):
    import config
    import agent.llm_provider as module
    from agent.reasoning.requirements import RequirementExtractor
    from test_reasoning_invariants import large_schema
    schema, captured = large_schema(), {}
    schema["sql"]["databases"]["synth"]["tables"]["Archive0"]["columns"]["measurement"] = {"type": "real"}
    previous = grouped()
    previous.nodes[1].expressions[1].expression.args[0].name = "measurement"
    monkeypatch.setattr(config, "ATLAS_PLANNING_MAX_TOKENS", 1024)
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            wire = compact_plan(grouped(), source_refs(schema))
            for requirement in wire["requirements"]: requirement["source_clause_ids"] = [0]
            return json.dumps(wire)
    RequirementExtractor(Provider()).propose("Analyze Observations", schema, previous=previous, diagnostics=verify_plan(previous, schema)[0].failures)
    assert {"Observations", "Groups", "Archive0"} <= captured["schema"]["sql"]["databases"]["synth"]["tables"].keys()


def test_compact_invalid_output_and_token_exhaustion_remain_bounded(monkeypatch):
    from agent.reasoning.engine import ReasoningEngine
    from agent.llm_provider import ModelOutputTruncated
    # Existing routing tests reload the provider module; align the injected type.
    monkeypatch.setattr("agent.reasoning.engine.ModelOutputTruncated", ModelOutputTruncated)
    for truncated in (False, True):
        class Provider:
            compact_planning = True
            def generate_analysis(self, *args):
                if truncated: raise ModelOutputTruncated("output exhausted", '{"nodes":[')
                return '{"wire_version":"atlas.compact.v1","nodes":[null]}'
        _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {}, {})
        assert result.get("error") and not result.get("clarification")
        assert metrics["model_calls"] <= 3 and result["rows"] == []
        if truncated:
            assert result["error"]["code"] == "MODEL_OUTPUT_LIMIT" and metrics["model_calls"] == 2


def test_schema_prefix_is_stable_and_unrelated_request_state_is_not_reused():
    from agent.reasoning.requirements import RequirementExtractor
    requests = []
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            requests.append(request)
            wire = compact_plan(grouped(), source_refs(sql_schema()))
            for requirement in wire["requirements"]: requirement["source_clause_ids"] = [0]
            return json.dumps(wire)
    for question in ("Analyze readings", "Aggregate readings per bucket"):
        RequirementExtractor(Provider()).propose(question, sql_schema(), history=[{"role": "user", "content": "Unrelated prior analysis"}])
    assert requests[0].split(',"question":')[0] == requests[1].split(',"question":')[0]
    assert all(json.loads(request)["conversation"] == [] for request in requests)


def test_output_exhaustion_gets_one_larger_bounded_complete_retry(tmp_path, monkeypatch):
    import config
    from agent.llm_provider import ModelOutputTruncated
    from agent.reasoning.engine import ReasoningEngine
    from test_general_analytical_execution import example_case
    monkeypatch.setattr("agent.reasoning.engine.ModelOutputTruncated", ModelOutputTruncated)
    monkeypatch.setattr(config, "ATLAS_PLANNING_MAX_TOKENS", 1024)
    monkeypatch.setattr(config, "ATLAS_REASONING_MAX_TOKENS", 8192)
    plan, schema, question, _, frames, expected = example_case(tmp_path, backend="excel", comparison=True)
    requests = []
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            context = json.loads(request)
            requests.append(context)
            if len(requests) == 1: raise ModelOutputTruncated("output capacity exhausted", '{"nodes":[')
            return json.dumps(fixture_wire(plan, schema, context["clauses"]))
    _, result, metrics = ReasoningEngine(Provider()).run(question, schema, {}, frames)
    assert result["verification"]["status"] == "VERIFIED" and result["rows"] == expected
    assert metrics["reasoning_model_calls"] == 2
    assert "output_capacity" not in requests[0] and requests[1]["output_capacity"] == 8192


def test_weighted_populations_and_fresh_results_survive_plan_reuse(tmp_path):
    from agent.reasoning.engine import ReasoningEngine
    from test_general_analytical_execution import example_case
    plan, schema, question, _, frames, _ = example_case(tmp_path, backend="excel", comparison=True)
    class Provider:
        compact_planning = True
        calls = 0
        def generate_analysis(self, system, request, grammar):
            self.calls += 1
            return json.dumps(fixture_wire(plan, schema, json.loads(request)["clauses"]))
    provider = Provider()
    engine = ReasoningEngine(provider)
    _, first, _ = engine.run(question, schema, {}, frames)
    assert [row["entity_key"] for row in first["rows"]] == [1, 4]
    # At 5.5, the first entity is above the unweighted entity mean but below
    # the observation-weighted mean. Using AVG(raw charges) also gives a wrong set.
    frames["Receipts"].loc[frames["Receipts"]["owner_key"] == 1, "customer_score"] = 5.5
    frames["Receipts"].loc[frames["Receipts"]["owner_key"] == 2, "customer_score"] = 9
    frames["Receipts"].loc[frames["Receipts"]["owner_key"] == 3, "customer_score"] = 1
    _, second, metrics = engine.run(question, schema, {}, frames)
    assert second["verification"]["status"] == "VERIFIED"
    assert [row["entity_key"] for row in second["rows"]] == [4]
    assert provider.calls == 1 and metrics["cache_hits"] >= 1


def test_overall_deadline_still_caps_a_longer_model_operation():
    grammar = proposal_schema()
    model = AsyncModel(delay=10)
    budget = ExecutionBudget(timeout_seconds=0.15, execution_reserve_seconds=0, model_operation_timeout_seconds=10)
    token = active_budget.set(budget)
    try:
        with pytest.raises(BudgetExceeded) as failure:
            async_provider(model).generate_analysis("system", "request", grammar)
        assert failure.value.code in {"MODEL_DEADLINE", "ANALYSIS_DEADLINE"}
    finally:
        active_budget.reset(token)
    assert model.closed and model.transport_closed and budget.model_metrics[0]["wall_seconds"] < 1
