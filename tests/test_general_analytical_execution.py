"""Executed examples with live discovery of disposable SQL/dataframe schemas.

The proposal provider is scripted: this proves verification/compilation/execution,
not the accuracy or availability of a remote model.
"""
import json
from pathlib import Path
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import associated_model_json, plan

from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    NamedExpression as N,
    Node,
    Order,
    SourceReference,
)
from agent.reasoning.engine import ReasoningEngine
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from metadata.schema_inspector import inspect_dataframe


ORIGINAL_QUESTIONS = [
    "Find the five restaurants with the highest total revenue.",
    "Identify restaurants whose average customer rating is above their city's average but whose revenue is below their city's average restaurant revenue.",
]


def example_case(directory, backend="sql", domain="restaurants", comparison=False):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entity_table, fact_table = ("Restaurants", "Receipts") if domain == "restaurants" else ("Devices", "SensorReadings")
    entity_id, fact_id, foreign_key = ("entity_key", "event_key", "owner_key")
    region, amount, score = ("city", "charged", "customer_score") if domain == "restaurants" else ("zone", "energy", "quality")
    counts, scores = [1, 3, 2, 4, 1, 2], [9., 3., 5., 9., 2., 5.]
    entities = pd.DataFrame({entity_id: range(1, 7), "label": [f"Entity {i}" for i in range(1, 7)], region: ["A"] * 3 + ["B"] * 3})
    records = [{foreign_key: i, amount: float(i * 10) / count, score: scores[i - 1]}
               for i, count in enumerate(counts, 1) for _ in range(count)]
    facts = pd.DataFrame(records)
    facts.insert(0, fact_id, range(1, len(facts) + 1))
    frames = {entity_table: entities, fact_table: facts}
    dbid = "discovered_fixture"
    connector = None
    if backend == "sql":
        path = directory / "analysis.db"
        with sqlite3.connect(path) as db:
            db.execute(f'CREATE TABLE "{entity_table}" ({entity_id} INTEGER PRIMARY KEY, label TEXT NOT NULL, {region} TEXT NOT NULL)')
            db.execute(f'CREATE TABLE "{fact_table}" ({fact_id} INTEGER PRIMARY KEY, {foreign_key} INTEGER NOT NULL REFERENCES "{entity_table}"({entity_id}), {amount} REAL, {score} REAL)')
            for table, frame in frames.items():
                frame.to_sql(table, db, if_exists="append", index=False)
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id=dbid)
        # Discover the physical schema, types, keys and relationships via the actual connector.
        schema = {"sql": {"databases": {dbid: connector.get_schema_metadata()}}, "excel": {}}
    else:
        schema = {"sql": {"databases": {}}, "excel": {name: inspect_dataframe(frame, name) for name, frame in frames.items()},
            "verified_relationships": [{"left": {"source": {"kind": "excel", "source_id": fact_table, "table": fact_table}, "columns": [foreign_key]},
                "right": {"source": {"kind": "excel", "source_id": entity_table, "table": entity_table}, "columns": [entity_id]}}]}
        schema["excel"][entity_table]["unique_constraints"] = [{"column_names": [entity_id]}]
        schema["excel"][entity_table]["columns"][entity_id].update(primary_key=True, nullable=False)
    schema["verified_definitions"] = {
        "revenue": f"Revenue means SUM({fact_table}.{amount}) per {domain[:-1]}.",
        "rating": f"Customer rating means AVG({fact_table}.{score}) per {domain[:-1]}.",
        "reference": f"Group revenue averages entity totals. Group customer rating averages individual non-NULL observations equally by {region}."}
    def source(identifier, table):
        return Node(id=identifier, kind="source", source=SourceReference(kind=backend, source_id=dbid if backend == "sql" else table, table=table))
    def field(name, ref, original=None): return N(name=name, expression=col(ref, original or name))
    def aggregate(name, op, ref, original): return N(name=name, expression=E(kind="aggregate", op=op, args=[col(ref, original)]))
    def equality(left, right, column, other=None): return E(kind="binary", op="eq", args=[col(left, column), col(right, other or column)])
    metric_outputs = [field(entity_id, "n2", foreign_key), aggregate("revenue", "sum", "n2", amount)]
    if comparison: metric_outputs.append(aggregate("rating", "avg", "n2", score))
    nodes = [source("n1", entity_table), source("n2", fact_table),
        Node(id="n3", kind="aggregate", inputs=["n2"], group_by=[entity_id], grain=[entity_id], expressions=metric_outputs),
        Node(id="n4", kind="join", inputs=["n1", "n3"], join_type="left", predicate=equality("n1", "n3", entity_id),
             expressions=[field(entity_id, "n1"), field("label", "n1"), field(region, "n1"), field("revenue", "n3")]
                + ([field("rating", "n3")] if comparison else []))]
    if comparison:
        nodes += [
            Node(id="n5", kind="aggregate", inputs=["n4"], group_by=[region], grain=[region], expressions=[field(region, "n4"), aggregate("group_revenue", "avg", "n4", "revenue")]),
            Node(id="n6", kind="join", inputs=["n1", "n2"], predicate=equality("n1", "n2", entity_id, foreign_key),
                 expressions=[field(region, "n1"), field(score, "n2")]),
            Node(id="n7", kind="aggregate", inputs=["n6"], group_by=[region], grain=[region], expressions=[field(region, "n6"), aggregate("group_rating", "avg", "n6", score)]),
            Node(id="n8", kind="join", inputs=["n5", "n7"], predicate=equality("n5", "n7", region),
                 expressions=[field(region, "n5"), field("group_revenue", "n5"), field("group_rating", "n7")]),
            Node(id="n9", kind="join", inputs=["n4", "n8"], predicate=equality("n4", "n8", region),
                 expressions=[field(entity_id, "n4"), field("label", "n4"), field("revenue", "n4"), field("rating", "n4"), field("group_revenue", "n8"), field("group_rating", "n8")]),
            Node(id="n10", kind="filter", inputs=["n9"], predicate=E(kind="binary", op="and", args=[
                E(kind="binary", op="gt", args=[col("n9", "rating"), col("n9", "group_rating")]),
                E(kind="binary", op="lt", args=[col("n9", "revenue"), col("n9", "group_revenue")])])),
            Node(id="n11", kind="project", inputs=["n10"], expressions=[field(entity_id, "n10"), field("label", "n10")])]
        fields = [(entity_id, "integer"), ("label", "string")]
    else:
        nodes += [Node(id="n5", kind="project", inputs=["n4"], expressions=[field(entity_id, "n4"), field("label", "n4"), field("revenue", "n4")]),
            Node(id="n6", kind="sort", inputs=["n5"], order_by=[Order(expression=col("n5", "revenue"), descending=True)], limit=5)]
        fields = [(entity_id, "integer"), ("label", "string"), ("revenue", "number")]
    p = plan(nodes, fields)
    p.contract.max_rows = None if comparison else 5
    if domain == "restaurants":
        question = ORIGINAL_QUESTIONS[int(comparison)]
    elif comparison:
        question = "Identify devices whose average customer rating is above their zone's average but whose revenue is below their zone's average device revenue."
    else:
        question = "Find the five devices with the highest total revenue."
    p.requirements[0].text = p.requirements[0].evidence = question
    # Independent oracle intentionally uses raw observation weights for rating,
    # and equally weighted entity totals for group revenue.
    entity_metrics = facts.groupby(foreign_key).agg(revenue=(amount, "sum"), rating=(score, "mean"))
    expected = entities.merge(entity_metrics, left_on=entity_id, right_index=True, how="left")
    if comparison:
        means = expected.groupby(region)["revenue"].mean()
        raw = facts.merge(entities, left_on=foreign_key, right_on=entity_id).groupby(region)[score].mean()
        expected = expected[(expected.rating > expected[region].map(raw)) & (expected.revenue < expected[region].map(means))]
    else:
        expected = expected.sort_values("revenue", ascending=False).head(5)
    return p, schema, question, connector, frames, expected[[f[0] for f in fields]].to_dict("records")


def run_example(directory, *, backend="sql", domain="restaurants", comparison=False):
    p, schema, question, connector, frames, expected = example_case(directory, backend, domain, comparison)
    captured = []
    class Provider:
        def generate_analysis(self, system, request, grammar):
            captured.append(json.loads(request))
            return associated_model_json(p, request)
        def generate_sql(self, *args, **kwargs):
            return SQLCompiler().compile(p, schema, question=question).query.model_dump_json()
    try:
        selected, result, metrics = ReasoningEngine(Provider()).run(question, schema,
            {connector.connection_id: connector} if connector else {}, frames if backend == "excel" else {})
        assert result["verification"]["status"] == "VERIFIED", result.get("error")
        assert result["rows"] == expected
        assert not result.get("clarification")
        if not comparison:
            assert all(value.op != "avg" for node in selected.nodes for named in node.expressions for value in named.expression.walk())
        return {"question": question, "backend": backend, "domain": domain, "live_model": False,
                "schema_discovered": True, "rows": result["rows"], "expected_rows": expected,
                "verification": result["verification"]["status"],
                "operations": [{"id": n.id, "kind": n.kind, "inputs": n.inputs, "group_by": n.group_by} for n in selected.topological()],
                "performance": metrics, "context": result.get("analysis_audit", {}).get("planning_context", [])}
    finally:
        if connector: connector.close()


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("domain", ["restaurants", "devices"])
@pytest.mark.parametrize("comparison", [False, True])
def test_original_and_unrelated_domains_execute_correct_stages(tmp_path, monkeypatch, backend, domain, comparison):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    result = run_example(tmp_path, backend=backend, domain=domain, comparison=comparison)
    assert result["performance"]["reasoning_model_calls"] == 1
    assert result["performance"]["sql_generation_calls"] == (1 if backend == "sql" else 0)
    if comparison:
        assert [r["entity_key"] for r in result["rows"]] == [1, 4]
    else:
        assert [r["entity_key"] for r in result["rows"]] == [6, 5, 4, 3, 2]
