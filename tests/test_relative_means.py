"""Reference-grain comparisons must preserve independent entity populations."""
from copy import deepcopy
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import sql_schema

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
    OutputContract,
    OutputField,
    Requirement,
    SourceReference,
)
from agent.reasoning.clause_coverage import decompose_question
from agent.reasoning.relative_means import lower_relative_means
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan


def relative_case(backend="sql", composite=False):
    schema = sql_schema()
    db = schema["sql"]["databases"]["synth"]
    db["tables"]["Charges"] = deepcopy(db["tables"]["Observations"])
    db["tables"]["Charges"]["name"] = "Charges"
    db["relationships"].append({**deepcopy(db["relationships"][0]), "from_table": "Charges"})
    if composite:
        db["tables"]["Groups"]["columns"]["title"].update(primary_key=True, nullable=False)
        for rel in db["relationships"]: rel.update(from_columns=["parent_id", "bucket"], to_columns=["id", "title"])
    if backend == "excel":
        schema = {"sql": {"databases": {}}, "excel": deepcopy(db["tables"]), "verified_relationships": [
            {"left": {"source": {"kind": "excel", "source_id": rel["from_table"], "table": rel["from_table"]}, "columns": rel["from_columns"]},
             "right": {"source": {"kind": "excel", "source_id": "Groups", "table": "Groups"}, "columns": rel["to_columns"]}} for rel in db["relationships"]]}
    schema["verified_definitions"] = {"reading": "Group reading means AVG(Observations.reading) for each group.",
        "charge": "Group charge means SUM(Charges.reading) for each group.",
        "reference": "Comparisons use the average of per-group metrics, excluding NULL metrics."}
    question = "Which groups have above-average readings but below-average charges?"
    clauses = decompose_question(question)
    req = Requirement(id="req_comparison", kind="comparison", text=question, evidence="Compare independently grouped metrics to population means", source_clause_ids=[c.id for c in clauses])
    def source(identifier, table): return Node(id=identifier, kind="source", source=SourceReference(kind=backend, source_id="synth" if backend == "sql" else table, table=table))
    left, right = source("observations", "Observations"), source("charges", "Charges")
    predicate = E(kind="binary", op="eq", args=[col(left.id, "parent_id"), col(right.id, "parent_id")])
    if composite: predicate = E(kind="binary", op="and", args=[predicate, E(kind="binary", op="eq", args=[col(left.id, "bucket"), col(right.id, "bucket")])])
    joined = Node(id="multiplied", kind="join", inputs=[left.id, right.id], predicate=predicate, expressions=[
        N(name="id", expression=col(left.id, "parent_id")), N(name="title", expression=col(left.id, "bucket")),
        N(name="reading", expression=col(left.id, "reading")), N(name="charge", expression=col(right.id, "reading"))])
    aggregate = Node(id="metrics", kind="aggregate", inputs=[joined.id], group_by=["id"] + (["title"] if composite else []),
        expressions=[N(name="id", expression=col(joined.id, "id")), *([N(name="title", expression=col(joined.id, "title"))] if composite else []),
            N(name="mean", expression=E(kind="aggregate", op="avg", args=[col(joined.id, "reading")])),
            N(name="total", expression=E(kind="aggregate", op="sum", args=[col(joined.id, "charge")]))])
    first = Node(id="high", kind="filter", inputs=[aggregate.id], predicate=E(kind="binary", op="gt", args=[col(aggregate.id, "mean"), E(kind="aggregate", op="avg", args=[col(aggregate.id, "mean")])]))
    second = Node(id="low", kind="filter", inputs=[first.id], predicate=E(kind="binary", op="lt", args=[col(first.id, "total"), E(kind="aggregate", op="avg", args=[col(first.id, "total")])]))
    output = Node(id="answer", kind="project", inputs=[second.id], expressions=[N(name="id", expression=col(second.id, "id")), *([N(name="title", expression=col(second.id, "title"))] if composite else [])])
    nodes = [left, right, joined, aggregate, first, second, output]
    for node in nodes: node.requirements = [req.id]
    p = AnalyticalPlan(question_clauses=clauses, requirements=[req], nodes=nodes, output=output.id,
        contract=OutputContract(fields=[OutputField(name="id", dtype="integer", requirements=[req.id]), *([OutputField(name="title", dtype="string", requirements=[req.id])] if composite else [])]))
    groups = pd.DataFrame({"id": [1, 2, 3, 4, 5], "title": ["a", "b", "c", "d", "e"]})
    values = [(1, "a", 9.)] * 10 + [(2, "b", 7.), (3, "c", 1.), (4, "d", 8.)]
    charges = [(1, "a", 40.), (1, "a", 60.), (2, "b", 1.), (3, "c", 100.), (5, "e", 1000.)]
    if composite:
        groups = pd.concat([groups, pd.DataFrame({"id": [1], "title": ["f"]})], ignore_index=True)
        values.append((1, "f", 9.)); charges.append((1, "f", 1.))
    def frame(values): return pd.DataFrame([{"id": i+1, "parent_id": k, "bucket": b, "reading": v, "recorded": pd.Timestamp("2025-01-01")} for i, (k,b,v) in enumerate(values)])
    return p, schema, question, {"Groups": groups, "Observations": frame(values), "Charges": frame(charges)}


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("composite", [False, True])
def test_relative_means_execute_independent_aggregates_and_references(tmp_path, monkeypatch, backend, composite):
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_dataframe_artifact, verify_sql_artifact
    from execution.sql_executor import SQLExecutor
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    p, schema, q, frames = relative_case(backend, composite)
    original = p.canonical()
    search = ToTController().search(p, schema, ExecutionBudget(max_reasoning_calls=0), question=q)
    assert search.report.verified, [(d.constraint, d.reason) for d in search.report.failures]
    assert search.repairs == 1 and p.canonical() == original
    if backend == "excel":
        c = DataFrameCompiler(); artifact = c.compile(search.plan, schema, question=q)
        verify_dataframe_artifact(artifact, search.plan, schema, question=q)
        result = c.execute(artifact, frames, schema, question=q)
    else:
        path = tmp_path / "reference.db"
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE "Groups" (id INTEGER NOT NULL, title TEXT NOT NULL, PRIMARY KEY(id,title))' if composite else 'CREATE TABLE "Groups" (id INTEGER PRIMARY KEY, title TEXT)')
            for table in ("Observations", "Charges"):
                db.execute('CREATE TABLE "' + table + '" (id INTEGER PRIMARY KEY, bucket TEXT, reading REAL, parent_id INT, recorded DATETIME, '
                    + ('FOREIGN KEY(parent_id,bucket) REFERENCES "Groups"(id,title))' if composite else 'FOREIGN KEY(parent_id) REFERENCES "Groups"(id))'))
            for name, frame in frames.items(): frame.to_sql(name, db, if_exists="append", index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
        try:
            schema["sql"]["databases"]["synth"].update(connector.get_schema_metadata())
            artifact = SQLCompiler().compile(search.plan, schema, question=q)
            verify_sql_artifact(artifact, search.plan, schema, question=q)
            result = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["synth"])
        finally: connector.close()
        tsql = deepcopy(schema); tsql["sql"]["databases"]["synth"].update(dialect="mssql", server_version="16.0")
        artifact = SQLCompiler().compile(search.plan, tsql, question=q)
        verify_sql_artifact(artifact, search.plan, tsql, question=q)
    expected = [{"id": 1}, {"id": 2}] if not composite else [{"id": 1, "title": "a"}, {"id": 1, "title": "f"}, {"id": 2, "title": "b"}]
    assert sorted(result["rows"], key=lambda r: (r["id"], r.get("title", ""))) == expected


@pytest.mark.parametrize("fault", ["raw_mean", "distinct_mean", "wrong_metric", "post_filter_population", "inner_roster", "or_true", "missing_comparison", "reverse", "limit"])
def test_relative_verifier_rejects_wrong_mean_or_population(fault):
    p, schema, q, _ = relative_case()
    fixed = lower_relative_means(p, schema, q)
    assert fixed
    scalar = next(n for n in fixed.nodes if n.id == "mean_population")
    selected = next(n for n in fixed.nodes if n.id == "mean_selected")
    if fault == "raw_mean": scalar.expressions[0].expression.args = [col("mean_fact_0", "reading")]
    if fault == "distinct_mean": scalar.expressions[0].expression.distinct = True
    if fault == "wrong_metric": scalar.expressions[0].expression.args[0].name = "atlas_entity_metric_1"
    if fault == "inner_roster": next(n for n in fixed.nodes if n.id == "mean_roster_1").join_type = "inner"
    if fault == "post_filter_population":
        position = fixed.nodes.index(scalar)
        scope = Node(id="changed_population", kind="filter", inputs=scalar.inputs[:], predicate=E(kind="binary", op="gt", args=[col(scalar.inputs[0], "atlas_entity_metric_0"), literal(8)]))
        fixed.nodes.insert(position, scope); scalar.inputs = [scope.id]
        for e in scalar.expressions: e.expression.args[0].ref = scope.id
    if fault == "or_true": selected.predicate = E(kind="binary", op="or", args=[selected.predicate, literal(True)])
    if fault == "missing_comparison": selected.predicate = selected.predicate.args[0]
    if fault == "reverse": selected.predicate.args[0].op = "lt"
    if fault == "limit": next(n for n in fixed.nodes if n.id == "mean_roster_1").limit = 3
    report, _ = verify_plan(fixed, schema, q)
    assert not report.verified
    assert any(d.constraint == "entity_grain" for d in report.failures), [(d.constraint, d.reason) for d in report.failures]


@pytest.mark.parametrize("fault", ["no_policy", "no_relationship", "ambiguous_relationship", "weighted", "qualified_metric", "extra_filter", "extra_scope", "extra_attribute_scope", "extra_calculation", "bad_join"])
def test_relative_lowering_refuses_unestablished_or_extra_semantics(fault):
    p, schema, q, _ = relative_case()
    if fault == "no_policy": del schema["verified_definitions"]["reference"]
    if fault == "no_relationship": schema["sql"]["databases"]["synth"]["relationships"] = []
    if fault == "ambiguous_relationship": schema["sql"]["databases"]["synth"]["relationships"].append({"from_table": "Observations", "from_columns": ["id"], "to_table": "Groups", "to_columns": ["id"]})
    if fault == "weighted": schema["verified_definitions"]["reference"] += " Use weighted averages."
    if fault == "qualified_metric": schema["verified_definitions"]["charge"] += " Only completed entries count."
    if fault == "extra_filter": p.nodes[-2].predicate.args[1] = literal(9)
    if fault == "extra_scope": q += " During the previous month."
    if fault == "extra_attribute_scope": q += " In the selected area."
    if fault == "extra_calculation": p.nodes[3].expressions.append(N(name="other", expression=E(kind="aggregate", op="max", args=[col("multiplied", "reading")])))
    if fault == "bad_join": p.nodes[2].predicate.args[0].name = "id"
    original = p.canonical()
    assert lower_relative_means(p, schema, q) is None
    assert p.canonical() == original


def test_relative_location_oracle_checks_selection_and_every_returned_value(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    path = live.prepare()
    with sqlite3.connect(path) as db:
        expected = db.execute(next(query for case, _, query in live.CASES if case == 26)).fetchall()
        assert expected
        rows = [{"location": location} for location, *_ in expected]
        assert live.relative_mean_answer_matches(rows, db)
        full = [{"location": location, "rating": rating, "revenue": revenue} for location, rating, revenue in expected]
        assert live.relative_mean_answer_matches(full, db)
        assert not live.relative_mean_answer_matches([], db)
        assert not live.relative_mean_answer_matches(rows + rows[:1], db)
        assert not live.relative_mean_answer_matches([dict(row, rating=-1) for row in rows], db)
        assert not live.relative_mean_answer_matches([dict(row, unknown=1) for row in rows], db)
        assert not live.relative_mean_answer_matches([{"rating": rating, "revenue": revenue} for _, rating, revenue in expected], db)


def test_two_metrics_on_one_fact_source_keep_distinct_aggregation_meanings():
    from agent.compilation.excel_compiler import DataFrameCompiler
    p, schema, q, frames = relative_case("excel")
    schema["verified_definitions"]["charge"] = "Group charge means SUM(Observations.reading) for each group."
    p.nodes[1].source = p.nodes[0].source.model_copy(deep=True)
    fixed = lower_relative_means(p, schema, q)
    assert fixed and verify_plan(fixed, schema, q)[0].verified
    compiler = DataFrameCompiler()
    result = compiler.execute(compiler.compile(fixed, schema, question=q), frames, schema, question=q)
    # Independent means: entity readings 9,7,1,8; totals 90,7,1,8.
    assert sorted(row["id"] for row in result["rows"]) == [2, 4]
