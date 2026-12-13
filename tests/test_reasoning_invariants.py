"""General relational invariants; identifiers come from synthetic metadata."""
import copy
import json
from unittest.mock import patch

from pydantic import ValidationError
import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    execute_sql,
    grouped,
    plan,
    source,
    sql_schema,
)

from agent.reasoning.ambiguity_resolver import clarification_questions
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
)
from agent.reasoning.requirements import (
    normalize_expression_wire,
    RequirementExtractor,
)
from agent.verification.constraint_registry import (
    Diagnostic,
    Status,
    VerificationReport,
)
from agent.verification.plan_verifier import verify_plan


@pytest.mark.parametrize("operator", ["sum", "avg", "min", "max", "count", "count_distinct"])
def test_legacy_aggregate_normalization_requires_exact_operands(operator):
    value = {"kind": "binary", "op": operator, "args": [{"kind": "column", "ref": "n1", "name": "measure"}]}
    assert normalize_expression_wire(value) == 1
    assert E.model_validate(value).kind == "aggregate"


@pytest.mark.parametrize("value", [
    {"kind": "binary", "op": "sum", "args": []},
    {"kind": "binary", "op": "avg", "args": [col("n1", "x").model_dump(), col("n1", "y").model_dump()]},
    {"kind": "binary", "op": "sum", "args": [col("n1", "x").model_dump()], "partition_by": [col("n1", "g").model_dump()]},
    {"kind": "binary", "op": "add", "args": [col("n1", "x").model_dump()]},
])
def test_ambiguous_or_invalid_signatures_are_not_reinterpreted(value):
    original = copy.deepcopy(value)
    assert normalize_expression_wire(value) == 0 and value == original
    with pytest.raises(ValidationError) as failure:
        E.model_validate(value)
    assert failure.value.errors()[0]["type"] == "operator_signature"


@pytest.mark.parametrize("constraint", ["backend_capability", "schema_reference", "grain_consistency", "dependency_validity", "join_relationship", "missing_preservation", "model_output"])
def test_internal_diagnostics_never_generate_clarification(constraint):
    report = VerificationReport(diagnostics=[Diagnostic(constraint=constraint, status=Status.UNRESOLVED,
        reason="Internal invariant failed")])
    assert clarification_questions(report) == []


def test_repair_context_exposes_immediate_schemas_and_dependencies():
    captured = {}
    p = grouped()
    p.nodes[-1].expressions[1].expression.args[0].name = "missing"
    report, _ = verify_plan(p, sql_schema())
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    RequirementExtractor(Provider()).propose("Analyze readings", sql_schema(), previous=p, diagnostics=report.failures)
    evidence = captured["repair_context"]["operations"]["a"]
    assert evidence["inputs"] == ["s"]
    assert "reading" in evidence["available_columns"]["s"]
    assert captured["repair_context"]["required_output_columns"] == ["bucket", "total", "records"]


def test_standalone_question_excludes_unrelated_conversation():
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    RequirementExtractor(Provider()).propose("Aggregate readings per bucket", sql_schema(),
        history=[{"role": "user", "content": "Compare unrelated city averages"}])
    assert captured["conversation"] == []


def test_capacity_exception_has_actual_budgets(monkeypatch):
    import agent.llm_provider as module
    provider = object.__new__(module.LLMProvider)
    provider.support_model = "configured-schema-model"
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 2048)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 2048)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 512)
    with pytest.raises(module.ModelContextExceeded) as failure:
        provider.generate_analysis("x" * 10000, "request", {})
    assert failure.value.diagnostics["reserved_output_tokens"] == 512
    assert failure.value.diagnostics["required_tokens"] > failure.value.diagnostics["configured_context_window"]


@pytest.mark.parametrize("operator,expected", [("sum", 20), ("avg", 20 / 3), ("count", 3), ("min", 4), ("max", 10), ("count_distinct", 3)])
def test_aggregate_signatures_execute_numeric_arguments(connector, operator, expected):
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], expressions=[
        N(name="value", expression=E(kind="aggregate", op=operator, args=[col("s", "reading")]))])],
        [("value", "integer" if operator.startswith("count") else "number")])
    assert execute_sql(p, connector)["rows"][0]["value"] == pytest.approx(expected)


def test_invalid_aggregate_input_and_nested_aggregate_require_separate_stages():
    p = grouped()
    p.nodes[1].expressions[1].expression.args[0].name = "bucket"
    report, _ = verify_plan(p, sql_schema())
    assert any(d.constraint == "type_compatibility" for d in report.failures)
    p = grouped()
    p.nodes[1].expressions[1].expression.args = [E(kind="aggregate", op="avg", args=[col("s", "reading")])]
    assert any("Nested aggregates" in d.reason for d in verify_plan(p, sql_schema())[0].failures)


def test_alias_derived_lineage_and_staged_aggregation(connector):
    from agent.reasoning.graph_builder import column_identity
    p = grouped()
    p.nodes += [Node(id="rename", kind="project", inputs=["a"], expressions=[N(name="renamed", expression=col("a", "total"))]),
        Node(id="mean", kind="aggregate", inputs=["rename"], expressions=[N(name="result", expression=E(kind="aggregate", op="avg", args=[col("rename", "renamed")]))])]
    p = plan(p.nodes, [("result", "number")])
    report, context = verify_plan(p, sql_schema())
    assert report.verified
    assert column_identity(p, "rename", "renamed") == ("a", "total")
    assert context.shapes["mean"].fields["result"].provenance == {("sql", "synth", "Observations", "reading")}
    assert execute_sql(p, connector)["rows"] == [{"result": 10}]


def test_projection_does_not_implicitly_inherit_derived_fields():
    from agent.reasoning.graph_builder import column_identity
    p = grouped()
    p.nodes.append(Node(id="derived", kind="derive", inputs=["a"], expressions=[N(name="kept", expression=col("a", "total"))]))
    assert column_identity(p, "derived", "records") is None


@pytest.mark.parametrize("required", [False, True])
def test_disconnected_branches_are_repaired_or_rejected_never_silently_removed(required):
    from agent.reasoning.tot_controller import ToTController
    from agent.runtime.execution_budget import ExecutionBudget
    p = grouped()
    p.nodes.append(Node(id="spare", kind="aggregate", inputs=["s"], expressions=[N(name="reference", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")]))]))
    if required:
        p.nodes.append(Node(id="qualified", kind="filter", inputs=["a"], predicate=E(kind="binary", op="gt", args=[col("a", "total"), col("spare", "reference")])))
        p.output = "qualified"
    report, _ = verify_plan(p, sql_schema())
    assert any(d.category == "GRAPH_VALIDATION_FAILURE" for d in report.failures)
    outcome = ToTController().search(p, sql_schema(), ExecutionBudget(max_reasoning_calls=0))
    if required:
        assert outcome.report.verified
        assert "spare" in {n.id for n in outcome.plan.nodes}
        assert any(n.kind == "join" for n in outcome.plan.nodes)
    else:
        assert not outcome.report.verified
        assert "spare" in {n.id for n in outcome.plan.nodes}


@pytest.mark.parametrize("dependency,error", [("missing", "Unknown dependency"), ("a", "cycle")])
def test_bad_dependency_graph_fails_before_execution(dependency, error):
    from agent.reasoning.analytical_ir import AnalyticalPlan
    payload = grouped().model_dump()
    payload["nodes"][0]["inputs"] = [dependency]
    with pytest.raises(ValidationError, match=error):
        AnalyticalPlan.model_validate(payload)


def test_identical_disconnected_computation_can_be_merged_with_equivalence():
    from agent.reasoning.graph_builder import merge_identical_nodes
    p = grouped()
    duplicate = p.nodes[-1].model_copy(deep=True)
    duplicate.id = "duplicate"
    p.nodes.append(duplicate)
    merged = merge_identical_nodes(p)
    assert len(merged.nodes) == 2 and verify_plan(merged, sql_schema())[0].verified


@pytest.mark.parametrize("question,count", [
    ("Find the five restaurants with the highest total revenue.", 5),
    ("Find the 5 devices with the lowest average temperature", 5),
    ("Show the top twenty-three groups by total", 23),
    ("Show the first seven entries", 7)])
def test_selection_count_and_subject_follow_literal_request(question, count):
    from agent.reasoning.question_operations import selection_facts
    facts = selection_facts(question)
    assert len(facts) == 1 and facts[0].count == count


def test_followup_keeps_relevant_user_context():
    captured = {}
    history = [{"role": "user", "content": "Analyze Observations"}]
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    RequirementExtractor(Provider()).propose("Now group those records by bucket", sql_schema(), history)
    assert captured["conversation"] == history


def test_context_serialization_deduplicates_metadata_without_dropping_columns():
    from agent.reasoning.requirements import physical_schema
    schema = sql_schema()
    db = schema["sql"]["databases"]["synth"]
    db["relationships"] *= 8
    original = copy.deepcopy(schema)
    physical = physical_schema(schema)
    assert len(physical["sql"]["databases"]["synth"]["relationships"]) == 1
    assert set(physical["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]) == set(db["tables"]["Observations"]["columns"])
    assert schema == original


def large_schema():
    schema = sql_schema()
    db = schema["sql"]["databases"]["synth"]
    for i in range(24):
        name = f"Archive{i}"
        db["tables"][name] = {"columns": {f"unrelated_field_{j}": {"type": "text"} for j in range(100)}}
        db["relationships"].append({"from_table": name, "from_columns": ["unrelated_field_0"], "to_table": "Groups", "to_columns": ["id"]})
    return schema


def test_context_capacity_fallback_retains_relevant_tables_and_paths(monkeypatch):
    import agent.llm_provider as module
    from agent.reasoning.planning_context import select_planning_schema
    captured = {}
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 1024)
    schema = large_schema()
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    extractor = RequirementExtractor(Provider())
    extractor.propose("Analyze Observations and Groups", schema)
    assert set(captured["schema"]["sql"]["databases"]["synth"]["tables"]) == {"Observations", "Groups"}
    assert len(captured["source_candidates"]["omitted_sources"]) == 24
    assert extractor.context_diagnostics[-1]["reason"] == "fits"
    # Required sources expand scope using inspected relationships, never guessed joins.
    archive = source("archive", "Archive0").source
    expanded = select_planning_schema("Analyze Observations", schema, required_sources=[archive], compact=True)
    assert {"Observations", "Groups", "Archive0"} <= expanded["sql"]["databases"]["synth"]["tables"].keys()


def test_context_capacity_cannot_discard_explicit_scope_or_required_columns(monkeypatch):
    import agent.llm_provider as module
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 2048)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 2048)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 1024)
    class Provider:
        def generate_analysis(self, *args):
            pytest.fail("Oversized essential context must fail before inference")
    with pytest.raises(module.ModelContextExceeded) as failure:
        RequirementExtractor(Provider()).propose("Analyze all sources", large_schema())
    assert failure.value.diagnostics["selected_table_count"] == 26


def test_reasoning_context_and_reserved_output_reach_ollama(monkeypatch):
    import agent.llm_provider as module
    from test_clause_and_runtime_fixes import AsyncModel, async_provider
    model = AsyncModel()
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 1024)
    async_provider(model).generate_analysis("system", "request", {})
    assert model.calls[0]["options"]["num_ctx"] == 8192
    assert model.calls[0]["options"]["num_predict"] == 1024


@pytest.mark.parametrize("constraint", ["grain_consistency", "schema_reference", "dependency_validity", "backend_capability"])
def test_internal_failures_reach_bounded_model_repair(constraint):
    from agent.reasoning.tot_controller import ToTController
    from agent.runtime.execution_budget import ExecutionBudget
    import agent.reasoning.tot_controller as module
    p = grouped()
    good = p.model_copy(deep=True)
    calls = []
    # Exercise the repair controller independently of which invariant produced it.
    failure = VerificationReport(diagnostics=[Diagnostic(constraint=constraint, status=Status.UNRESOLVED, reason="Internal failure")])
    def verify(candidate, *args):
        return (verify_plan(candidate, sql_schema()) if candidate is good else (failure, None))
    def alternative(previous, diagnostics):
        calls.append(diagnostics)
        good.nodes[1].nulls = "ignore"
        return good
    with patch.object(module, "verify_plan", side_effect=verify), patch.object(module, "deterministic_repair", return_value=(None, set())):
        outcome = ToTController().search(p, sql_schema(), ExecutionBudget(), alternative=alternative)
    assert calls and outcome.report.verified


@pytest.mark.parametrize("failure_kind", ["operator", "lineage", "graph", "model"])
def test_engine_never_asks_user_to_fix_internal_plans(failure_kind):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    if failure_kind == "lineage":
        p.nodes[1].expressions[1].expression.args[0].name = "absent"
    elif failure_kind == "graph":
        p.nodes.append(source("unrelated", "Groups"))
    class Provider:
        def generate_analysis(self, system, request, schema):
            if failure_kind == "model":
                return "invalid JSON"
            raw = json.loads(associated_model_json(p, request))
            if failure_kind == "operator":
                raw["nodes"][1]["expressions"][1]["expression"]["args"] = []
            return json.dumps(raw)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {}, {})
    assert result.get("error") and "clarification" not in result
    assert "refine" not in result["answer"].casefold()
    assert metrics["model_calls"] <= 3


def test_expression_proposal_grammar_rejects_mistyped_operator():
    from agent.reasoning.analytical_ir import AnalyticalPlan
    schema = AnalyticalPlan.model_json_schema()["$defs"]["Expression"]
    binary = [branch for branch in schema["oneOf"] if branch["properties"]["kind"]["const"] == "binary"]
    assert len(binary) == 1
    assert "sum" not in binary[0]["properties"]["op"]["enum"]
    assert binary[0]["properties"]["args"]["minItems"] == binary[0]["properties"]["args"]["maxItems"] == 2


def test_identical_cyclic_model_repairs_stop_with_graph_diagnostics():
    from agent.reasoning.engine import ReasoningEngine
    captured = []
    payload = grouped().model_dump()
    payload["nodes"][0]["inputs"] = ["a"]
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.append(json.loads(request))
            return associated_model_json(payload, request)
    _, result, metrics = ReasoningEngine(Provider()).run("Analyze readings", sql_schema(), {}, {})
    assert metrics["model_calls"] == 2
    assert result["error"]["code"] == "PLAN_REPAIR_NO_PROGRESS"
    assert result["error"]["category"] == "GRAPH_VALIDATION_FAILURE"
    assert captured[1]["repair_diagnostics"][0]["constraint"] == "dependency_validity"
    assert "clarification" not in result


def test_failed_request_state_does_not_contaminate_next_question(connector):
    from agent.reasoning.engine import ReasoningEngine
    captured = []
    class Provider:
        failing = True
        def generate_analysis(self, system, request, schema):
            captured.append(json.loads(request))
            p = grouped()
            if self.failing:
                p.nodes[1].expressions[1].expression.args[0].name = "absent"
            return associated_model_json(p, request)
    provider = Provider()
    engine = ReasoningEngine(provider)
    _, failed, _ = engine.run("Compare readings", sql_schema(), {}, {})
    assert failed.get("error")
    provider.failing = False
    _, result, metrics = engine.run("Aggregate readings per bucket", sql_schema(), {"synth": connector}, {},
        history=[{"role": "user", "content": "Compare readings"}, {"role": "assistant", "content": failed["answer"]}])
    assert result["verification"]["status"] == "VERIFIED" and metrics["reasoning_model_calls"] == 1
    assert captured[-1]["conversation"] == []
    assert not {"previous_plan", "repair_diagnostics", "prior_repair_failures"}.intersection(captured[-1])


def test_missing_derived_alias_does_not_pin_unrelated_schema_during_repair(monkeypatch):
    import agent.llm_provider as module
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 1024)
    captured = []
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.append(json.loads(request))
            return associated_model_json(grouped(), request)
    extractor = RequirementExtractor(Provider())
    previous = grouped()
    previous.nodes.append(Node(id="f", kind="filter", inputs=["a"], predicate=E(kind="binary", op="gt", args=[col("a", "absent_derived_alias"), E(kind="literal", value=0)])))
    previous.output = "f"
    schema = large_schema()
    failures = verify_plan(previous, schema)[0].failures
    extractor.propose("Analyze Observations", schema, previous=previous, diagnostics=failures)
    assert extractor.context_diagnostics[-1]["selected_table_count"] == 1
    extractor.propose("Analyze Observations", schema, previous=previous, diagnostics=failures)
    assert captured[-1]["prior_repair_failures"]


def test_missing_physical_field_expands_only_evidence_backed_candidates(monkeypatch):
    import agent.llm_provider as module
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 8192)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 4096)
    monkeypatch.setattr(module, "ATLAS_REASONING_MAX_TOKENS", 1024)
    schema = large_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Archive0"]["columns"]["new_measure"] = {"type": "real"}
    previous = grouped()
    previous.nodes[1].expressions[1].expression.args[0].name = "new_measure"
    captured = {}
    class Provider:
        def generate_analysis(self, system, request, schema):
            captured.update(json.loads(request))
            return associated_model_json(grouped(), request)
    RequirementExtractor(Provider()).propose("Analyze Observations", schema, previous=previous, diagnostics=verify_plan(previous, schema)[0].failures)
    assert set(captured["schema"]["sql"]["databases"]["synth"]["tables"]) == {"Observations", "Groups", "Archive0"}


def test_legacy_aggregate_wire_passes_all_verifiers_before_execution(connector):
    from agent.reasoning.engine import ReasoningEngine
    p = grouped()
    p.nodes[1].expressions.append(N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")])))
    p = plan(p.nodes, [("bucket", "string"), ("total", "number"), ("records", "integer"), ("mean", "number")])
    class Provider:
        def generate_analysis(self, system, request, schema):
            raw = json.loads(associated_model_json(p, request))
            for named in raw["nodes"][1]["expressions"]:
                if named["expression"]["kind"] == "aggregate":
                    named["expression"]["kind"] = "binary"
            return json.dumps(raw)
    _, result, metrics = ReasoningEngine(Provider()).run("Summarize readings per bucket", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["wire_normalizations"] == 3 and metrics["reasoning_model_calls"] == 1
    values = {row["bucket"]: row for row in result["rows"]}
    assert values["x"] == {"bucket": "x", "total": 10, "records": 2, "mean": 5}


@pytest.mark.parametrize("entity_token", ["g", "s"])
def test_grouping_node_token_requires_proven_requested_entity_keys(entity_token):
    from agent.reasoning.analytical_ir import Order
    from agent.reasoning.schema_repairs import repair_group_node_identifiers
    from agent.reasoning.tot_controller import ToTController
    from agent.runtime.execution_budget import ExecutionBudget
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="key", expression=col("g", "id")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=[entity_token],
             expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "reading")]))]),
        Node(id="out", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "total"), descending=True)], limit=5)],
        [("title", "string"), ("total", "number")])
    question = "Find the five groups with the highest total reading."
    if entity_token == "s":
        assert repair_group_node_identifiers(p, sql_schema(), question) == set()
        assert p.nodes[3].group_by == ["s"]
    else:
        assert repair_group_node_identifiers(p, sql_schema(), question) == {"a"}
        assert p.nodes[3].group_by == p.nodes[3].grain == ["key"]
        outcome = ToTController().search(p, sql_schema(), ExecutionBudget(max_reasoning_calls=0), question=question)
        assert outcome.report.verified, [(d.constraint, d.reason) for d in outcome.report.failures]


def test_window_partition_cannot_hide_another_window_or_grouping_stage():
    window = E(kind="window", op="avg", args=[col("s", "reading")], partition_by=[col("s", "bucket")], frame_end=None)
    p = plan([source(), Node(id="w", kind="project", inputs=["s"], expressions=[N(name="mean", expression=window)])], [("mean", "number")])
    assert verify_plan(p, sql_schema())[0].verified
    nested = p.model_copy(deep=True)
    nested.nodes[1].expressions[0].expression.partition_by = [window.model_copy(deep=True)]
    assert any("Nested windows" in d.reason for d in verify_plan(nested, sql_schema())[0].failures)
    grouped_window = p.model_copy(deep=True)
    grouped_window.nodes[1].kind = "aggregate"
    grouped_window.nodes[1].group_by = grouped_window.nodes[1].grain = ["mean"]
    assert any("Grouping expression" in d.reason for d in verify_plan(grouped_window, sql_schema())[0].failures)
