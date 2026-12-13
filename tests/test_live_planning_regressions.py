"""Evidence-bound metrics and stale references, independent of production names."""
import json
import sqlite3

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

from agent.reasoning.analytical_ir import (
    col,
    Definition,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
)
from agent.reasoning.requirements import RequirementExtractor
from agent.reasoning.schema_repairs import forward_ancestor_columns
from agent.reasoning.tot_controller import deterministic_repair
from agent.verification.plan_verifier import verify_plan


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_stale_aggregate_alias_repairs_to_producer_and_executes(backend, connector):
    p = grouped(backend)
    p.nodes.append(Node(id="ranked", kind="sort", inputs=["a"],
                        order_by=[Order(expression=col("s", "total"), descending=True)]))
    p.output = "ranked"
    schema = sql_schema() if backend == "sql" else excel_schema()
    report, _ = verify_plan(p, schema)
    assert any(d.constraint == "schema_reference" for d in report.failures)
    before = p.canonical()
    fixed, affected = deterministic_repair(p, report, schema)
    assert p.canonical() == before
    assert "ranked" in affected
    assert fixed.nodes[-1].order_by[0].expression == col("a", "total")
    assert verify_plan(fixed, schema)[0].verified
    result = execute_sql(fixed, connector) if backend == "sql" else execute_frame(fixed)
    values = {row["bucket"]: (row["total"], row["records"]) for row in result["rows"]}
    assert values == {"x": (10, 2), "y": (None, 1), None: (10, 1)}


def test_raw_field_cannot_be_rebound_to_same_named_aggregate():
    p = grouped()
    p.nodes[-1].expressions[1].name = "reading"
    p.nodes.append(Node(id="o", kind="project", inputs=["a"],
                        expressions=[N(name="reading", expression=col("s", "reading"))]))
    p.output = "o"
    forward_ancestor_columns(p, sql_schema())
    assert p.nodes[-1].expressions[0].expression.ref == "s"
    assert not verify_plan(p, sql_schema())[0].verified


def test_missing_physical_field_cannot_be_forwarded_as_a_projection():
    p = plan([source(), Node(id="p", kind="project", inputs=["s"],
        expressions=[N(name="id", expression=col("s", "id"))]),
        Node(id="o", kind="output", inputs=["p"], expressions=[N(name="absent", expression=col("s", "absent"))])],
        [("absent", "number")])
    original = p.canonical()
    assert forward_ancestor_columns(p, sql_schema()) == set()
    assert p.canonical() == original
    assert not verify_plan(p, sql_schema())[0].verified


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_unsupported_metric_label_stays_unresolved(backend):
    p = grouped(backend)
    p.nodes[-1].expressions[1].name = "efficiency"
    p.contract.fields[1].name = "efficiency"
    report, _ = verify_plan(p, sql_schema() if backend == "sql" else excel_schema(),
                            "Show efficiency by bucket")
    assert any(d.constraint == "business_definition" and d.status.value == "UNRESOLVED"
               and d.category == "USER_AMBIGUITY" for d in report.failures)


def test_unrelated_approved_definition_cannot_authorize_metric_relabeling():
    p = grouped()
    p.nodes[-1].expressions[1].name = p.contract.fields[1].name = "efficiency"
    p.nodes[-1].definitions = ["observed"]
    p.definitions = [Definition(id="observed", origin="metadata", text="Observed means SUM(Observations.reading).", evidence="verified")]
    schema = sql_schema()
    schema["verified_definitions"] = {"observed": p.definitions[0].text}
    assert any(d.constraint == "business_definition" for d in verify_plan(p, schema, "Show observed and efficiency by bucket")[0].failures)


def test_unrequested_average_needs_an_aggregation_rule():
    p = grouped()
    p.nodes[-1].expressions[1].name = p.contract.fields[1].name = "reading"
    p.nodes[-1].expressions[1].expression.op = "avg"
    report, _ = verify_plan(p, sql_schema(), "Show reading by bucket")
    assert any(d.category == "USER_AMBIGUITY" and "aggregated" in d.reason for d in report.failures)
    assert verify_plan(p, sql_schema(), "Show average reading by bucket")[0].verified


@pytest.mark.parametrize("question,partitioned", [
    ("Which unit generated the most throughput?", False),
    ("Which unit generated the most throughput in each zone?", True)])
def test_generated_extrema_require_correct_selection_scope(question, partitioned):
    from agent.reasoning.question_operations import selection_facts
    facts = selection_facts(question)
    assert len(facts) == 1 and facts[0].count == 1 and facts[0].ranking
    assert facts[0].per_group == partitioned


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_authoritative_metric_binding_keeps_correct_numbers(backend, connector):
    p = grouped(backend)
    p.nodes[-1].expressions[1].name = "efficiency"
    p.contract.fields[1].name = "efficiency"
    schema = sql_schema() if backend == "sql" else excel_schema()
    schema["verified_definitions"] = {"efficiency": "Efficiency means SUM(Observations.reading)."}
    assert verify_plan(p, schema, "Show efficiency by bucket")[0].verified
    result = execute_sql(p, connector, schema) if backend == "sql" else execute_frame(p, schema)
    assert {r["bucket"]: r["efficiency"] for r in result["rows"]} == {"x": 10, "y": None, None: 10}


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_supported_derived_expression_survives_missing_projection(backend, connector):
    p = plan([source(backend=backend),
        Node(id="d", kind="derive", inputs=["s"], definitions=["delta"], expressions=[
            N(name="delta", expression=E(kind="binary", op="sub", args=[col("s", "reading"), col("s", "parent_id")]))]),
        Node(id="p", kind="project", inputs=["d"], expressions=[N(name="label", expression=E(kind="literal", value="kept"))]),
        Node(id="o", kind="output", inputs=["p"], expressions=[N(name="delta", expression=col("d", "delta"))])],
        [("delta", "number")])
    p.definitions = [Definition(id="delta", origin="metadata", text="Delta is reading minus parent_id.", evidence="verified")]
    schema = sql_schema() if backend == "sql" else excel_schema()
    schema["verified_definitions"] = {"delta": "Delta is reading minus parent_id."}
    report, _ = verify_plan(p, schema)
    assert not report.verified
    fixed, affected = deterministic_repair(p, report, schema)
    assert {"p", "o"} <= affected
    assert verify_plan(fixed, schema)[0].verified
    result = execute_sql(fixed, connector, schema) if backend == "sql" else execute_frame(fixed, schema)
    assert [r["delta"] for r in result["rows"]] == [3, 5, None, None]


def test_nonexistent_fields_and_text_arithmetic_remain_invalid():
    for name in ["absent", "bucket"]:
        p = grouped()
        p.nodes[-1].expressions[1].expression.args[0].name = name
        report, _ = verify_plan(p, sql_schema())
        assert not report.verified
        assert any(d.constraint in {"schema_reference", "type_compatibility"} for d in report.failures)


def test_hyphenated_per_group_extremum_cannot_be_text_maximum():
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["parent_id"], grain=["parent_id"],
        expressions=[N(name="parent_id", expression=col("s", "parent_id")),
                     N(name="winner", expression=E(kind="aggregate", op="max", args=[col("s", "bucket")]))])],
        [("parent_id", "integer"), ("winner", "string")])
    report, _ = verify_plan(p, sql_schema(), "Show the most-requested bucket in each parent_id")
    assert not report.verified
    assert any(d.constraint == "question_operations" for d in report.failures)


def test_source_with_missing_physical_fields_is_not_frozen_during_repair():
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Alternate"] = {"columns": {"missing": {"type": "real"}}}
    previous = grouped()
    previous.nodes[-1].expressions[1].expression.args[0].name = "missing"
    report, _ = verify_plan(previous, schema)
    captured = {}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            from agent.reasoning.planning_wire import compact_plan
            from test_planner_performance import source_refs
            payload = compact_plan(grouped(), source_refs(schema))
            payload["requirements"][0]["source_clause_ids"] = [0]
            return json.dumps(payload)
    RequirementExtractor(Provider()).propose("Analyze readings", schema, previous=previous, diagnostics=report.failures)
    # A full reconstruction is required when the missing physical dependency invalidates every node.
    assert "repairable_nodes" not in captured
    assert "Alternate" in str(captured["schema"])


def test_alias_repair_patch_preserves_valid_source_and_aggregate():
    previous = grouped()
    class Initial:
        def generate_analysis(self, system, request, grammar):
            return associated_model_json(previous, request)
    schema = sql_schema()
    previous = RequirementExtractor(Initial()).propose("Analyze readings", schema)
    previous.nodes.append(Node(id="o", kind="sort", inputs=["a"], order_by=[Order(expression=col("s", "total"), descending=True)]))
    previous.output = "o"
    schema = sql_schema()
    report, _ = verify_plan(previous, schema)
    captured = {}
    class Provider:
        compact_planning = True
        def generate_analysis(self, system, request, grammar):
            captured.update(json.loads(request))
            return json.dumps({"wire_version": "atlas.patch.v1", "nodes": [{"id": "o", "kind": "sort", "inputs": ["a"],
                "order_by": [{"expression": ["a", "total"], "descending": True}], "requirements": [previous.requirements[0].id]}]})
    fixed = RequirementExtractor(Provider()).propose("Analyze readings", schema, previous=previous, diagnostics=report.failures)
    assert "s" not in captured["repairable_nodes"]
    for name in ["s", "a"]:
        assert next(n for n in fixed.nodes if n.id == name) == next(n for n in previous.nodes if n.id == name)
    assert verify_plan(fixed, schema)[0].verified


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("related", [True, False])
def test_related_field_requires_real_relationship_and_preserves_totals(backend, related, connector):
    schema = sql_schema() if backend == "sql" else excel_schema()
    first, lookup = source(backend=backend), source("g", "Groups", backend)
    if backend == "excel" and related:
        schema["verified_relationships"] = [{"left": {"source": first.source.model_dump(), "columns": ["parent_id"]},
                                              "right": {"source": lookup.source.model_dump(), "columns": ["id"]}}]
    if backend == "sql" and not related:
        schema["sql"]["databases"]["synth"]["relationships"] = []
    p = plan([first, lookup,
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["parent_id"], grain=["parent_id"], expressions=[
            N(name="parent_id", expression=col("s", "parent_id")),
            N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))]),
        Node(id="j", kind="join", inputs=["a", "g"], predicate=E(kind="binary", op="eq", args=[col("a", "parent_id"), col("g", "id")]),
            expressions=[N(name="title", expression=col("g", "title")), N(name="total", expression=col("a", "total"))])],
        [("title", "string"), ("total", "number")])
    report, _ = verify_plan(p, schema)
    if not related:
        assert not report.verified and any(d.constraint == "join_relationship" for d in report.failures)
        return
    assert report.verified
    rows = execute_sql(p, connector, schema)["rows"] if backend == "sql" else execute_frame(p, schema)["rows"]
    assert {r["title"]: r["total"] for r in rows} == {"a": 10, "b": None}


@pytest.fixture(params=["sql", "xlsx", "csv"])
def measured_events(request, tmp_path, monkeypatch):
    import pandas as pd
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from metadata.schema_inspector import inspect_dataframe
    from agent.reasoning.analytical_ir import SourceReference
    frame = pd.DataFrame({"venue": ["A", "A", "B", "B"], "item": ["z", "a", "z", "a"],
                          "margin": [10, 10, 40, 8], "units": [2, 5, 1, 3], "rating": [4, 2, 5, 3]})
    c = None
    if request.param == "sql":
        path = tmp_path / "events.db"
        with sqlite3.connect(path) as db: frame.to_sql("Events", db, index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        c = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="events")
        schema = {"sql": {"databases": {"events": c.get_schema_metadata()}}, "excel": {}}
        ref = SourceReference(kind="sql", source_id="events", table="Events")
    else:
        path = tmp_path / ("events." + request.param)
        if request.param == "xlsx":
            frame.to_excel(path, index=False)
            frame = pd.read_excel(path)
        else:
            frame.to_csv(path, index=False)
            frame = pd.read_csv(path)
        schema = {"sql": {"databases": {}}, "excel": {"Events": inspect_dataframe(frame, "Events")}}
        ref = SourceReference(kind="excel", source_id="Events", table="Events")
    yield schema, c, frame, ref
    if c: c.close()


def run_events(p, fixture, question):
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact, verify_dataframe_artifact
    from execution.sql_executor import SQLExecutor
    schema, c, frame, _ = fixture
    report, _ = verify_plan(p, schema, question)
    assert report.verified, [(d.constraint, d.reason) for d in report.failures]
    if c:
        artifact = SQLCompiler().compile(p, schema, question=question)
        verify_sql_artifact(artifact, p, schema)
        return SQLExecutor(c).execute(artifact.query)["rows"]
    compiler = DataFrameCompiler()
    artifact = compiler.compile(p, schema, question=question)
    verify_dataframe_artifact(artifact, p, schema)
    return compiler.execute(artifact, {"Events": frame}, schema, question=question, max_rows=100)["rows"]


def test_supported_measure_and_per_group_winner_have_independent_oracle(measured_events):
    _, _, _, ref = measured_events
    p = plan([Node(id="s", kind="source", source=ref),
        Node(id="totals", kind="aggregate", inputs=["s"], group_by=["venue"], grain=["venue"], expressions=[
            N(name="venue", expression=col("s", "venue")),
            N(name="margin", expression=E(kind="aggregate", op="sum", args=[col("s", "margin")]))]),
        Node(id="items", kind="aggregate", inputs=["s"], group_by=["venue", "item"], grain=["venue", "item"], expressions=[
            N(name="venue", expression=col("s", "venue")), N(name="item", expression=col("s", "item")),
            N(name="units", expression=E(kind="aggregate", op="sum", args=[col("s", "units")]))]),
        Node(id="ranked", kind="project", inputs=["items"], expressions=[
            N(name="venue", expression=col("items", "venue")), N(name="item", expression=col("items", "item")),
            N(name="units", expression=col("items", "units")),
            N(name="position", expression=E(kind="window", op="row_number", partition_by=[col("items", "venue")],
                order_by=[Order(expression=col("items", "units"), descending=True), Order(expression=col("items", "item"))]))]),
        Node(id="winner", kind="filter", inputs=["ranked"],
            predicate=E(kind="binary", op="eq", args=[col("ranked", "position"), E(kind="literal", value=1)])),
        Node(id="j", kind="join", inputs=["totals", "winner"],
            predicate=E(kind="binary", op="eq", args=[col("totals", "venue"), col("winner", "venue")]), expressions=[
                N(name="venue", expression=col("totals", "venue")), N(name="margin", expression=col("totals", "margin")),
                N(name="item", expression=col("winner", "item"))])],
        [("venue", "string"), ("margin", "integer"), ("item", "string")])
    rows = run_events(p, measured_events, "Show total margin by venue and top 1 item by total units in each venue")
    assert sorted(rows, key=lambda r: r["venue"]) == [
        {"venue": "A", "margin": 20, "item": "a"}, {"venue": "B", "margin": 48, "item": "a"}]


def test_supported_measure_with_explicit_rating_aggregation_and_order(measured_events):
    _, _, _, ref = measured_events
    p = plan([Node(id="s", kind="source", source=ref),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["venue"], grain=["venue"], expressions=[
            N(name="venue", expression=col("s", "venue")),
            N(name="margin", expression=E(kind="aggregate", op="sum", args=[col("s", "margin")])),
            N(name="rating", expression=E(kind="aggregate", op="avg", args=[col("s", "rating")]))]),
        Node(id="o", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "rating"), descending=True)])],
        [("venue", "string"), ("margin", "integer"), ("rating", "number")])
    rows = run_events(p, measured_events, "Show total margin and average rating by venue sorted by rating descending")
    assert rows == [{"venue": "B", "margin": 48, "rating": 4}, {"venue": "A", "margin": 20, "rating": 3}]
