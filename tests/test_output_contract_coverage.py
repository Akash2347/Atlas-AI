"""Output contracts and coverage require executable evidence, not annotations."""
import json

import pandas as pd
import pytest

from agent.reasoning.planning_wire import PATCH_VERSION, proposal_schema, VERSION
from agent.reasoning.requirements import RequirementExtractor
from agent.verification.plan_verifier import verify_plan
from metadata.schema_inspector import inspect_dataframe


def case(grouped=True, *, table="Readings", label="Unit", measure="Amount"):
    frame = pd.DataFrame({label: ["a", "a", "b", "c", "d", "e", "f"], measure: [10., 10., 19., 17., 15., 13., 11.]})
    schema = {"sql": {"databases": {}}, "excel": {table: inspect_dataframe(frame, table)}}
    wire = {"wire_version": VERSION, "requirements": [
        {"id": "req_m", "kind": "metric", "text": "total", "source_clause_ids": [0]},
        {"id": "req_d", "kind": "dimension", "text": label, "source_clause_ids": [0]}],
        "nodes": [{"id": "n1", "kind": "aggregate", "inputs": ["s0"],
            "expressions": {"total": ["sum", ["s0", measure]]}, "requirements": ["req_m"]},
            {"id": "n2", "kind": "sort", "inputs": ["n1"], "order_by": [{"expression": ["n1", "total"], "descending": True}], "requirements": ["req_m"]},
            {"id": "n3", "kind": "limit", "inputs": ["n2"], "limit": 5, "requirements": ["req_m"]}],
        "output": "n3", "contract": {"fields": [{"name": label, "requirements": ["req_d"]}, {"name": "total", "requirements": ["req_m"]}]}}
    if grouped: wire["nodes"][0]["group_by"] = [label]
    return wire, schema, {table: frame}, f"Find the five {label} with the highest total {measure}"


def extract(wire, schema, question):
    class Provider:
        compact_planning = True
        def generate_analysis(self, *args): return json.dumps(wire)
    return RequirementExtractor(Provider()).propose(question, schema)


def test_recorded_failure_shape_names_the_missing_field_and_blocking_aggregate():
    wire, schema, _, question = case(False)
    p = extract(wire, schema, question)
    report, _ = verify_plan(p, schema, question)
    failures = [d for d in report.failures if d.constraint in {"output_contract", "requirement_coverage"}]
    assert not report.verified and p.contract.max_rows is None
    assert failures and all(d.node == "n1" for d in failures)
    assert all("Unit" in " ".join(d.evidence) for d in failures)
    assert any("Amount" in " ".join(d.evidence) for d in failures)
    assert p.nodes[1].group_by == []  # No guessed aggregation grain.


@pytest.mark.parametrize("table,label,measure", [("Readings", "Unit", "Amount"), ("Events", "Sector", "Energy")])
def test_materialized_grouping_has_semantic_dimension_coverage_without_repeated_tags(table, label, measure):
    wire, schema, _, question = case(table=table, label=label, measure=measure)
    p = extract(wire, schema, question)
    assert verify_plan(p, schema, question)[0].verified
    named = next(e for n in p.nodes if n.id == "n1" for e in n.expressions if e.name == label)
    assert named.expression.name == label


def test_contract_case_alias_uses_available_column_and_retains_order_and_limit():
    wire, schema, _, question = case()
    wire["contract"]["fields"][0]["name"] = "unit"
    p = extract(wire, schema, question)
    report, ctx = verify_plan(p, schema, question)
    assert report.verified
    assert set(ctx.shapes[p.output].fields) == {"unit", "total"}
    assert next(n for n in p.nodes if n.id == p.output).expressions[0].expression.name == "Unit"


def test_legacy_explicit_requirement_output_tracks_a_proved_contract_alias():
    wire, schema, _, question = case()
    wire["requirements"][1]["outputs"] = ["Unit"]
    wire["contract"]["fields"][0]["name"] = "unit"
    p = extract(wire, schema, question)
    assert verify_plan(p, schema, question)[0].verified
    assert next(r for r in p.requirements if r.kind == "dimension").outputs == ["unit"]


@pytest.mark.parametrize("kind", ["metric", "dimension", "filter", "comparison", "ranking", "calculation"])
def test_annotations_and_literal_outputs_cannot_fake_requirement_semantics(kind):
    wire, schema, _, _ = case()
    wire["requirements"] = [{"id": "req_x", "kind": kind, "text": "requested analysis", "source_clause_ids": [0]}]
    wire["nodes"] = [{"id": "n1", "kind": "project", "inputs": ["s0"], "expressions": {"answer": 7}, "requirements": ["req_x"]}]
    wire["output"] = "n1"
    wire["contract"] = {"fields": [{"name": "answer", "requirements": ["req_x"]}]}
    p = extract(wire, schema, "Analyze readings")
    assert any(d.constraint == "requirement_coverage" and d.requirement for d in verify_plan(p, schema)[0].failures)


def test_typed_aggregate_grammar_does_not_force_distinct_or_allow_implicit_grain():
    schema = proposal_schema()
    aggregate = [b for b in schema["$defs"]["TypedExpression"]["oneOf"] if b["properties"]["kind"]["const"] == "aggregate"]
    assert aggregate and all(b["properties"]["distinct"].get("const") is not True for b in aggregate)
    node = next(b for b in schema["$defs"]["Node"]["oneOf"] if b["properties"]["kind"]["enum"] == ["aggregate"])
    assert "group_by" in node["required"]


def test_missing_dimension_gets_local_patch_with_exact_schema_and_frozen_contract():
    wire, schema, _, question = case(False)
    previous = extract(wire, schema, question)
    report, _ = verify_plan(previous, schema, question)
    captured = {}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            assert captured["reply_format"] == PATCH_VERSION
            metric = previous.nodes[1].requirements[0]
            return json.dumps({"wire_version": PATCH_VERSION, "nodes": [{"id": "n1", "kind": "aggregate", "inputs": ["s0"],
                "group_by": ["Unit"], "expressions": {"total": ["sum", ["s0", "Amount"]]}, "requirements": [metric]}]})
    fixed = RequirementExtractor(Provider()).propose(question, schema, previous=previous, diagnostics=report.failures)
    assert "previous_plan" not in captured and "s0" in captured["boundary_schemas"]
    assert captured["repair_context"]["operations"]["n1"]["available_columns"]["s0"] == ["Amount", "Unit"]
    assert captured["repair_contract"]["fields"] == previous.contract.model_dump(mode="json", exclude_defaults=True)["fields"]
    assert verify_plan(fixed, schema, question)[0].verified


def test_complete_engine_executes_grouped_compact_plan(tmp_path):
    from agent.reasoning.engine import ReasoningEngine
    wire, schema, frames, question = case()
    class Provider:
        compact_planning = True
        def generate_analysis(self, *args): return json.dumps(wire)
    _, result, metrics = ReasoningEngine(Provider()).run(question, schema, {}, frames)
    assert result["verification"]["status"] == "VERIFIED"
    assert result["rows"] == [{"Unit": name, "total": value} for name, value in zip("abcde", [20., 19., 17., 15., 13.])]
    assert metrics["reasoning_model_calls"] == 1


def test_distinct_measure_weighting_needs_evidence_and_is_never_silently_changed():
    wire, schema, _, question = case()
    wire["nodes"][0]["expressions"]["total"] = {"kind": "aggregate", "op": "sum", "args": [["s0", "Amount"]], "distinct": True}
    p = extract(wire, schema, question)
    assert any(d.constraint == "defined_metric" and d.node == "n1" for d in verify_plan(p, schema, question)[0].failures)
    assert next(e for n in p.nodes if n.id == "n1" for e in n.expressions if e.name == "total").expression.distinct
    assert not any("DISTINCT" in d.reason for d in verify_plan(p, schema, question + " using distinct Amount values")[0].failures)


def test_omitted_bag_projection_is_restored_but_aggregation_and_distinct_are_barriers():
    from agent.reasoning.analytical_ir import Node, NamedExpression, col
    from agent.reasoning.planning_wire import materialize_columns
    wire, schema, _, question = case()
    p = extract(wire, schema, question)
    p.nodes.append(Node(id="answer", kind="project", inputs=[p.output], expressions=[NamedExpression(name="total", expression=col(p.output, "total"))]))
    p.output = "answer"
    assert verify_plan(materialize_columns(p, schema), schema, question)[0].verified
    p.nodes[-1].expressions = [NamedExpression(name="total", expression=col("n3", "total"))]
    p.nodes[-1].duplicates = "distinct"
    assert not verify_plan(materialize_columns(p, schema), schema, question)[0].verified


def test_case_collisions_are_not_guessed_or_projection_aliased():
    wire, schema, _, question = case()
    wire["nodes"][0]["expressions"]["TOTAL"] = ["max", ["s0", "Amount"]]
    wire["contract"]["fields"][1]["name"] = "Total"
    p = extract(wire, schema, question)
    assert any(d.constraint == "output_contract" for d in verify_plan(p, schema, question)[0].failures)


@pytest.mark.parametrize("dialect", ["sqlite", "mssql"])
def test_aggregate_renames_compile_with_strict_contract_and_sqlglot(dialect):
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    wire, schema, _, question = case()
    metadata = schema["excel"].pop("Readings")
    schema["sql"]["databases"] = {"synthetic": {"dialect": dialect, "parameter_style": "named", "tables": {"Readings": metadata}, "relationships": []}}
    wire["nodes"][0]["group_by"] = ["unit_alias"]
    wire["nodes"][0]["expressions"]["unit_alias"] = ["s0", "Unit"]
    wire["contract"]["fields"][0]["name"] = "unit_alias"
    p = extract(wire, schema, question)
    assert verify_plan(p, schema, question)[0].verified
    artifact = SQLCompiler().compile(p, schema, question=question)
    verify_sql_artifact(artifact, p, schema, question=question)
    assert "unit_alias" in artifact.query.sql


def test_multistage_aggregation_keeps_distinct_grains_and_alias_dependencies():
    from agent.reasoning.engine import ReasoningEngine
    wire, schema, frames, _ = case()
    wire["requirements"] = wire["requirements"][:1]
    wire["nodes"] = wire["nodes"][:1] + [{"id": "n4", "kind": "aggregate", "inputs": ["n1"], "group_by": [],
        "expressions": {"mean": ["avg", ["n1", "total"]]}, "requirements": ["req_m"]}]
    wire["output"] = "n4"
    wire["contract"] = {"fields": [{"name": "mean", "requirements": ["req_m"]}]}
    class Provider:
        compact_planning = True
        def generate_analysis(self, *args): return json.dumps(wire)
    p, result, _ = ReasoningEngine(Provider()).run("Find the average of total Amount per Unit", schema, {}, frames)
    assert result["verification"]["status"] == "VERIFIED"
    assert result["rows"][0]["mean"] == pytest.approx(95 / 6)
    assert [n.group_by for n in p.nodes if n.kind == "aggregate"] == [["Unit"], []]


def test_unrelated_requests_do_not_reuse_contract_fields_or_requirement_state():
    from agent.reasoning.engine import ReasoningEngine
    contexts = []
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            contexts.append(json.loads(request))
            return json.dumps(current[0])
    engine = ReasoningEngine(Provider())
    for table, label, measure in [("Readings", "Unit", "Amount"), ("Signals", "Zone", "Power")]:
        current = case(table=table, label=label, measure=measure)
        _, result, _ = engine.run(current[3], current[1], {}, current[2], history=[{"role": "user", "content": "An unrelated earlier analysis"}])
        assert result["verification"]["status"] == "VERIFIED" and set(result["rows"][0]) == {label, "total"}
    assert len(contexts) == 2 and all(context["conversation"] == [] for context in contexts)
