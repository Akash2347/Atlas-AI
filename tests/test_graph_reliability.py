"""Schema-independent grouping, repair and capacity boundaries."""
import json

import pytest
from test_atlas_v2 import (
    associated_model_json,
    connector,
    excel_schema,
    execute_frame,
    execute_sql,
    grouped,
    plan,
    source,
    sql_schema,
)

from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
)
from agent.reasoning.graph_builder import candidate_fingerprint
from agent.reasoning.grouping import normalize_grouping
from agent.reasoning.planning_wire import compact_plan, materialize_columns
from agent.reasoning.requirements import RequirementExtractor
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan


def two_dimensions(backend="sql"):
    return plan([source(backend=backend), Node(id="a", kind="aggregate", inputs=["s"],
        group_by=["s.bucket", "parent_id"], grain=["bucket", "parent_id"], expressions=[
            N(name="segment", expression=col("s", "bucket")),
            N(name="parent_id", expression=col("s", "parent_id")),
            N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("segment", "string"), ("parent_id", "integer"), ("total", "number")],
        grain=["segment", "parent_id"], unique=True)


@pytest.mark.parametrize("dimensions", [1, 2])
@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_grouping_aliases_and_composite_keys_execute(dimensions, backend, connector):
    schema = sql_schema() if backend == "sql" else excel_schema()
    p = two_dimensions(backend) if dimensions == 2 else grouped(backend)
    if dimensions == 1:
        p.nodes[-1].expressions[0].name = "segment"
        p.contract.fields[0].name = p.contract.grain[0] = "segment"
    original = p.canonical()
    report, _ = verify_plan(p, schema)
    assert not report.verified
    outcome = ToTController().search(p, schema, ExecutionBudget(max_reasoning_calls=0))
    assert outcome.report.verified, outcome.report.model_dump()
    assert p.canonical() == original
    assert outcome.plan.nodes[-1].group_by == (["segment", "parent_id"] if dimensions == 2 else ["segment"])
    rows = (execute_sql(outcome.plan, connector) if backend == "sql" else execute_frame(outcome.plan))["rows"]
    assert {row["segment"]: row["total"] for row in rows} == {"x": 10, "y": None, None: 10}


def test_missing_group_projection_is_materialized_but_metric_is_never_invented():
    p = two_dimensions()
    p.nodes[-1].group_by[0] = p.nodes[-1].grain[0] = "bucket"
    p.contract.fields[0].name = p.contract.grain[0] = "bucket"
    p.nodes[-1].expressions.pop(0)
    materialize_columns(p, sql_schema())
    assert verify_plan(p, sql_schema())[0].verified
    p.nodes[-1].expressions = [e for e in p.nodes[-1].expressions if e.name != "total"]
    materialize_columns(p, sql_schema())
    assert not verify_plan(p, sql_schema())[0].verified
    assert not any(e.name == "total" for e in p.nodes[-1].expressions)


def test_grain_aliases_follow_downstream_projection():
    p = two_dimensions()
    p.nodes.append(Node(id="out", kind="project", inputs=["a"], requirements=["r"],
        grain=["segment", "parent_id"], expressions=[N(name="category", expression=col("a", "segment")),
            N(name="owner", expression=col("a", "parent_id")), N(name="total", expression=col("a", "total"))]))
    p.output = "out"
    p.contract.fields[0].name, p.contract.fields[1].name = "category", "owner"
    p.contract.grain = ["segment", "parent_id"]
    materialize_columns(p, sql_schema())
    assert p.contract.grain == p.nodes[-1].grain == ["category", "owner"]
    assert verify_plan(p, sql_schema())[0].verified


def test_physical_lineage_survives_multiple_renames():
    p = grouped()
    projection = Node(id="renamed", kind="project", inputs=["s"], requirements=["r"], expressions=[
        N(name="renamed_bucket", expression=col("s", "bucket")), N(name="reading", expression=col("s", "reading"))])
    p.nodes.insert(1, projection)
    aggregate = p.nodes[-1]
    aggregate.inputs = ["renamed"]
    aggregate.expressions[0].expression = col("renamed", "renamed_bucket")
    aggregate.expressions[0].name = "category"
    aggregate.expressions[1].expression.args = [col("renamed", "reading")]
    aggregate.group_by = aggregate.grain = ["s.bucket"]
    p.contract.fields[0].name = p.contract.grain[0] = "category"
    materialize_columns(p, sql_schema())
    assert aggregate.group_by == aggregate.grain == ["category"]
    assert verify_plan(p, sql_schema())[0].verified


@pytest.mark.parametrize("token", ["not_a_field", "s.reading"])
def test_unknown_or_transformed_grouping_is_not_reinterpreted(token):
    p = grouped()
    p.nodes[-1].group_by = p.nodes[-1].grain = [token]
    if token == "s.reading":
        p.nodes[-1].expressions[0].expression = E(kind="unary", op="abs", args=[col("s", "reading")])
    _, ctx = verify_plan(p, sql_schema())
    normalize_grouping(p, ctx)
    if token == "not_a_field":
        assert token in p.nodes[-1].group_by
    else:
        assert p.nodes[-1].expressions[0].expression.op == "abs"
    report, ctx = verify_plan(p, sql_schema())
    assert not report.verified and ctx.shapes["a"].keys == []


def test_multiple_aliases_for_one_field_remain_ambiguous():
    p = grouped()
    p.nodes[-1].expressions[0].name = "one"
    p.nodes[-1].expressions.append(N(name="two", expression=col("s", "bucket")))
    _, ctx = verify_plan(p, sql_schema())
    normalize_grouping(p, ctx)
    assert p.nodes[-1].group_by == ["bucket"]
    outcome = ToTController().search(p, sql_schema(), ExecutionBudget(max_reasoning_calls=0))
    assert not outcome.report.verified


@pytest.mark.parametrize("invalid", ["duplicate", "aggregate", "missing_input", "different_grain"])
def test_invalid_groups_never_certify_unique_keys(invalid):
    p = grouped()
    a = p.nodes[-1]
    if invalid == "duplicate":
        a.group_by = a.grain = ["bucket", "bucket"]
    elif invalid == "aggregate":
        a.group_by = a.grain = ["bucket", "total"]
    elif invalid == "missing_input":
        a.expressions[0].expression.name = "missing"
    else:
        a.grain = ["total"]
    report, ctx = verify_plan(p, sql_schema())
    assert not report.verified and ctx.shapes["a"].keys == []


@pytest.mark.parametrize("wire", [False, True])
def test_initial_and_repaired_candidates_share_normalization(wire):
    from agent.reasoning.clause_coverage import decompose_question
    from test_planner_performance import source_refs
    question, schema = "Analyze readings", sql_schema()
    p = two_dimensions()
    clauses = [c.model_dump() for c in decompose_question(question)]
    p.requirements[0].source_clause_ids = [c["id"] for c in clauses]
    refs = source_refs(schema)
    raw = json.dumps(compact_plan(p, refs)) if wire else associated_model_json(p, json.dumps({"clauses": clauses}))
    extractor = RequirementExtractor(None)
    initial = extractor._parse_proposal(raw, question, schema, [], clauses, "exploratory", sources=refs, previous=None, repairable=set())
    repaired = extractor._parse_proposal(raw, question, schema, [], clauses, "exploratory", sources=refs, previous=initial, repairable=set())
    assert initial.canonical() == repaired.canonical()
    assert verify_plan(initial, schema)[0].verified


def test_legacy_and_current_imports_use_one_extractor():
    from agent.reasoning.requirements import RequirementExtractor as Legacy
    assert Legacy is RequirementExtractor


def test_qualified_group_demands_missing_join_projection():
    p = grouped()
    p.nodes.insert(1, source("lookup", "Groups"))
    join = Node(id="joined", kind="join", inputs=["s", "lookup"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("lookup", "id")]),
        expressions=[N(name="reading", expression=col("s", "reading"))], requirements=["r"])
    p.nodes.insert(2, join)
    aggregate = p.nodes[-1]
    aggregate.inputs = ["joined"]
    aggregate.expressions = aggregate.expressions[1:]
    aggregate.expressions[0].expression.args = [col("joined", "reading")]
    aggregate.group_by = aggregate.grain = ["s.bucket"]
    materialize_columns(p, sql_schema())
    assert aggregate.group_by == ["bucket"]
    assert verify_plan(p, sql_schema())[0].verified


def test_equal_spelling_from_two_lineages_is_ambiguous():
    p = grouped()
    p.nodes.insert(1, source("lookup", "Groups"))
    p.nodes.insert(2, Node(id="joined", kind="join", inputs=["s", "lookup"], requirements=["r"],
        predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("lookup", "id")]),
        expressions=[N(name="left_key", expression=col("s", "id")),
                     N(name="right_key", expression=col("lookup", "id")),
                     N(name="reading", expression=col("s", "reading"))]))
    aggregate = p.nodes[-1]
    aggregate.inputs = ["joined"]
    aggregate.expressions = [N(name="left_key", expression=col("joined", "left_key")),
        N(name="right_key", expression=col("joined", "right_key")),
        N(name="total", expression=E(kind="aggregate", op="sum", args=[col("joined", "reading")]))]
    aggregate.group_by = aggregate.grain = ["id"]
    materialize_columns(p, sql_schema())
    assert aggregate.group_by == ["id"]
    assert not verify_plan(p, sql_schema())[0].verified


def test_normalization_does_not_mutate_frozen_patch_operations():
    p = two_dimensions()
    original = p.canonical()
    materialize_columns(p, sql_schema(), mutable=set())
    assert p.canonical() == original


@pytest.mark.parametrize("collision", [False, True])
def test_ancestor_dependency_token_after_filter_preserves_composite_dimensions(collision):
    p, schema = two_dimensions(), sql_schema()
    if collision:
        schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["s"] = {"type": "integer"}
    p.nodes.insert(1, Node(id="filtered", kind="filter", inputs=["s"], requirements=["r"],
        predicate=E(kind="binary", op="gt", args=[col("s", "reading"), E(kind="literal", value=0)])))
    aggregate = p.nodes[-1]
    aggregate.inputs = ["filtered"]
    aggregate.group_by = aggregate.grain = ["s", "segment", "parent_id"]
    for named in aggregate.expressions:
        for value in named.expression.walk():
            if value.kind == "column":
                value.ref = "filtered"
    outcome = ToTController().search(p, schema, ExecutionBudget(max_reasoning_calls=0))
    assert outcome.report.verified != collision
    if not collision:
        assert outcome.plan.nodes[-1].group_by == ["segment", "parent_id"]


def test_original_question_executes_with_two_supported_dimensions():
    import pandas as pd
    from agent.reasoning.engine import ReasoningEngine
    from metadata.schema_inspector import inspect_dataframe
    question = "Show all the total sales made by each person in each region."
    frame = pd.DataFrame({"person": ["p", "p", "p", "q"], "region": ["a", "a", "b", "a"], "sales": [2., 3., 7., 11.]})
    schema = {"sql": {"databases": {}}, "excel": {"synthetic": inspect_dataframe(frame, "synthetic")}}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            ref = json.loads(request)["schema"]["excel"]["synthetic"]["ref"]
            return json.dumps({"wire_version": "atlas.compact.v1", "requirements": [
                {"id": "req_1", "kind": "metric", "text": question, "source_clause_ids": [0]}],
                "nodes": [{"id": "n1", "kind": "aggregate", "inputs": [ref], "group_by": ["person", ref + ".region"],
                    "expressions": {"individual": [ref, "person"], "area": [ref, "region"], "total": ["sum", [ref, "sales"]]},
                    "requirements": ["req_1"]}], "output": "n1", "contract": {"grain": ["individual", "area"], "unique_grain": True,
                    "fields": [{"name": name, "requirements": ["req_1"]} for name in ("individual", "area", "total")]}})
    _, result, metrics = ReasoningEngine(Provider()).run(question, schema, {}, {"synthetic": frame})
    assert result["verification"]["status"] == "VERIFIED", result
    assert {(r["individual"], r["area"]): r["total"] for r in result["rows"]} == {("p", "a"): 5., ("p", "b"): 7., ("q", "a"): 11.}
    assert metrics["reasoning_model_calls"] == 1


def test_equivalent_failed_model_proposal_stops_after_one_attempt():
    p = grouped()
    p.nodes[-1].expressions[1].expression.args[0].name = "missing"
    calls = []
    def alternative(previous, failures):
        calls.append(failures)
        payload = previous.model_dump_json().replace('"a"', '"renamed_operation"').replace('"s"', '"renamed_source"')
        return type(p).model_validate_json(payload)
    result = ToTController().search(p, sql_schema(), ExecutionBudget(), alternative=alternative)
    assert len(calls) == 1 and not result.report.verified
    assert result.candidates[-1]["failure_reason"] == "NO_VERIFICATION_PROGRESS"


def test_fingerprint_ignores_alias_renames_but_keeps_computations():
    p, changed = grouped(), grouped()
    changed.nodes[-1].expressions[1].name = changed.contract.fields[1].name = "renamed_total"
    assert candidate_fingerprint(p) == candidate_fingerprint(changed)
    changed.nodes[-1].expressions[1].expression.op = "avg"
    assert candidate_fingerprint(p) != candidate_fingerprint(changed)


def test_verified_model_repair_cannot_erase_original_requirements():
    p = grouped()
    p.requirements[0].outputs = ["total"]
    p.nodes[-1].expressions[1].expression.args[0].name = "missing"
    def alternative(previous, failures):
        candidate = grouped()
        candidate.requirements[0].text = "a different request"
        return candidate
    result = ToTController().search(p, sql_schema(), ExecutionBudget(), alternative=alternative)
    assert not result.report.verified
    assert any(d["constraint"] == "requirement_coverage" for d in result.candidates[-1]["failures"])


@pytest.mark.parametrize("dialect", ["mssql", "mysql"])
def test_repaired_composite_group_compiles_for_sql_adapters(dialect):
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    p, schema = two_dimensions(), sql_schema(dialect)
    materialize_columns(p, schema)
    assert verify_plan(p, schema)[0].verified
    artifact = SQLCompiler().compile(p, schema)
    verify_sql_artifact(artifact, p, schema)
    assert "GROUP BY" in artifact.query.sql


@pytest.mark.parametrize("available", [0, 511, 512, 513, 900])
def test_context_minimum_boundary_reports_actual_shortfall(monkeypatch, available):
    import agent.llm_provider as module
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", 2048)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", 2048)
    monkeypatch.setattr(module.LLMProvider, "_estimated_tokens", staticmethod(lambda text: 1024))
    # Fixed estimated input+headroom is 1536; vary configured capacity exactly.
    maximum = 1536 + 128 + available
    monkeypatch.setattr(module, "ATLAS_REASONING_NUM_CTX", maximum)
    monkeypatch.setattr(module, "OLLAMA_NUM_CTX", maximum)
    budget = module.analysis_context_budget("system", "request", max_output_tokens=900)
    assert budget["reserved_output_tokens"] >= budget["minimum_output_tokens"] == 512
    assert budget["required_tokens"] == 1536 + 128 + budget["reserved_output_tokens"]
    assert budget["shortfall_tokens"] == max(0, 512 - available)
    assert (budget["reason"] == "fits") == (available >= 512)
    assert budget["effective_context_window"] <= maximum


@pytest.mark.parametrize("capacity", [True, 0, -1, 1.5, "512"])
def test_invalid_output_capacity_is_rejected(capacity):
    from agent.llm_provider import analysis_context_budget
    with pytest.raises(ValueError):
        analysis_context_budget("system", "request", max_output_tokens=capacity)
