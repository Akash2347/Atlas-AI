"""Recorded-period policy lowering and independent SQL/dataframe answers."""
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
from agent.reasoning.temporal_policy import lower_recorded_period_policy
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan
from agent.verification.result_verifier import verify_result


def temporal_case(backend="sql", composite=False, unit="month"):
    schema = sql_schema()
    db = schema["sql"]["databases"]["synth"]
    if composite:
        db["tables"]["Groups"]["columns"]["title"].update(primary_key=True, nullable=False)
        db["relationships"][0].update(from_columns=["parent_id", "bucket"], to_columns=["id", "title"])
    if backend == "excel":
        schema = {"sql": {"databases": {}}, "excel": deepcopy(db["tables"]), "verified_relationships": [{
            "left": {"source": {"kind": "excel", "source_id": "Observations", "table": "Observations"}, "columns": db["relationships"][0]["from_columns"]},
            "right": {"source": {"kind": "excel", "source_id": "Groups", "table": "Groups"}, "columns": db["relationships"][0]["to_columns"]}}]}
    definitions = {"reading": "Group mean reading means AVG(Observations.reading) for each group.",
        "declining-reading": "Declining readings over time means the latest recorded calendar-" + unit +
        " average reading is lower than the immediately previous recorded calendar-" + unit +
        " average for that group. Missing " + unit + "s do not establish a decline."}
    schema["verified_definitions"] = definitions
    question = "Identify groups with declining readings over time."
    clauses = decompose_question(question)
    requirements = [Requirement(id="req_" + name, kind="definition", text=text,
        evidence="verified_definitions." + name, source_clause_ids=[c.id for c in clauses]) for name, text in definitions.items()]
    fact = Node(id="n1", kind="source", source=SourceReference(kind=backend, source_id="synth" if backend == "sql" else "Observations", table="Observations"))
    owner = Node(id="n2", kind="source", source=SourceReference(kind=backend, source_id="synth" if backend == "sql" else "Groups", table="Groups"))
    predicate = E(kind="binary", op="eq", args=[col(fact.id, "parent_id"), col(owner.id, "id")])
    keys = ["parent_id"]
    if composite:
        keys.append("bucket")
        predicate = E(kind="binary", op="and", args=[predicate, E(kind="binary", op="eq", args=[col(fact.id, "bucket"), col(owner.id, "title")])])
    joined = Node(id="n3", kind="join", inputs=[fact.id, owner.id], predicate=predicate,
        expressions=[*[N(name=name, expression=col(fact.id, name)) for name in keys], N(name="reading", expression=col(fact.id, "reading"))])
    metric = Node(id="n4", kind="aggregate", inputs=[joined.id], group_by=[owner.id, joined.id],
        expressions=[N(name="mean", expression=E(kind="aggregate", op="avg", args=[col(joined.id, "reading")]))])
    selected = Node(id="n5", kind="filter", inputs=[metric.id], predicate=E(kind="binary", op="lt", args=[col(metric.id, "mean"), col(metric.id, "mean")]))
    for node in (joined, metric, selected): node.requirements = [requirements[0].id]
    fields = [("id", "integer"), *(([("title", "string")]) if composite else []), ("mean", "number")]
    plan = AnalyticalPlan(question_clauses=clauses, requirements=requirements, nodes=[fact, owner, joined, metric, selected], output=selected.id,
        contract=OutputContract(fields=[OutputField(name=name, dtype=dtype, requirements=[requirements[0].id]) for name, dtype in fields]))
    dates = ["2025-01-10", "2025-01-20", "2025-02-10", "2025-01-10", "2025-02-10", "2025-01-10", "2025-03-10", "2025-01-10"]
    if unit == "year":
        dates = ["2024-01-10" if value.startswith("2025-01") else "2025-01-10" if value.startswith("2025-02") else "2027-01-10" for value in dates]
    groups = {"id": [1, 2, 3, 4], "title": ["a", "b", "c", "d"]}
    observations = {"id": list(range(1, 9)), "bucket": ["a", "a", "a", "b", "b", "c", "c", "d"],
        "reading": [6., 4., 3., 2., 4., 9., 5., 8.], "parent_id": [1, 1, 1, 2, 2, 3, 3, 4], "recorded": pd.to_datetime(dates)}
    if composite:
        groups["id"].append(1); groups["title"].append("e")
        for name, values in {"id": [9, 10], "bucket": ["e", "e"], "reading": [5., 8.], "parent_id": [1, 1], "recorded": pd.to_datetime([dates[0], dates[2]])}.items():
            if name == "recorded": observations[name] = observations[name].append(values)
            else: observations[name].extend(values)
    return plan, schema, question, {"Groups": pd.DataFrame(groups), "Observations": pd.DataFrame(observations)}


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize("unit", ["month", "year"])
def test_recorded_period_policy_executes_latest_adjacent_comparison(tmp_path, monkeypatch, backend, composite, unit):
    from agent.compilation.excel_compiler import DataFrameCompiler
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_dataframe_artifact, verify_sql_artifact
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from execution.sql_executor import SQLExecutor
    p, schema, question, frames = temporal_case(backend, composite, unit)
    original = p.canonical()
    found = ToTController().search(p, schema, ExecutionBudget(max_reasoning_calls=0), question=question)
    assert found.report.verified, [(d.constraint, d.reason) for d in found.report.failures]
    assert found.repairs == 1 and p.canonical() == original and found.plan.requirements == p.requirements
    if backend == "excel":
        artifact = DataFrameCompiler().compile(found.plan, schema, question=question)
        verify_dataframe_artifact(artifact, found.plan, schema, question=question)
        result = DataFrameCompiler().execute(artifact, frames, schema, question=question)
    else:
        path = tmp_path / "history.db"
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE "Groups" (id INTEGER NOT NULL, title TEXT NOT NULL, PRIMARY KEY(id,title))' if composite else 'CREATE TABLE "Groups" (id INTEGER PRIMARY KEY, title TEXT)')
            db.execute('CREATE TABLE "Observations" (id INTEGER PRIMARY KEY, bucket TEXT, reading REAL, parent_id INT, recorded DATETIME, '
                + ('FOREIGN KEY(parent_id,bucket) REFERENCES "Groups"(id,title))' if composite else 'FOREIGN KEY(parent_id) REFERENCES "Groups"(id))'))
            for name, frame in frames.items(): frame.to_sql(name, db, if_exists="append", index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
        try:
            artifact = SQLCompiler().compile(found.plan, schema, question=question)
            verify_sql_artifact(artifact, found.plan, schema, question=question)
            result = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["synth"])
        finally: connector.close()
        tsql = deepcopy(schema)
        tsql["sql"]["databases"]["synth"].update(dialect="mssql", server_version="16.0")
        compiled = SQLCompiler().compile(found.plan, tsql, question=question)
        verify_sql_artifact(compiled, found.plan, tsql, question=question)
    verified = verify_result(found.plan, result)
    assert verified["rows"] == ([{"id": 1, "title": "a", "mean": 3.0}] if composite else [{"id": 1, "mean": 3.0}])


@pytest.mark.parametrize("blocked", ["unknown_policy", "weighted", "qualified_metric", "unknown_date", "unknown_relationship", "ambiguous_relationship", "filtered", "limited", "wrong_metric"])
def test_temporal_lowering_requires_complete_verified_semantics(blocked):
    p, schema, question, _ = temporal_case()
    db = schema["sql"]["databases"]["synth"]
    if blocked == "unknown_policy": del schema["verified_definitions"]["declining-reading"]
    if blocked == "weighted": schema["verified_definitions"]["declining-reading"] += " Use weighted averages."
    if blocked == "qualified_metric": schema["verified_definitions"]["reading"] += " Only completed records are included."
    if blocked == "unknown_date": db["tables"]["Observations"]["columns"]["other_recorded"] = {"type": "datetime"}
    if blocked == "unknown_relationship": db["relationships"] = []
    if blocked == "ambiguous_relationship": db["relationships"].append({"from_table": "Observations", "from_columns": ["id"], "to_table": "Groups", "to_columns": ["id"]})
    if blocked == "filtered": p.nodes[-1].predicate.args[1] = literal(4)
    if blocked == "limited": p.nodes[-1].limit = 1
    if blocked == "wrong_metric": p.nodes[-2].expressions[0].expression.args[0].name = "parent_id"
    original = p.canonical()
    assert lower_recorded_period_policy(p, schema, question) is None
    assert p.canonical() == original


@pytest.mark.parametrize("fault", ["reverse", "wrong_lag", "no_latest", "wrong_latest", "no_adjacency", "or_true", "partial_partition", "extra_history_filter", "unused_correct_metric"])
def test_temporal_verifier_rejects_incomplete_or_misbound_comparisons(fault):
    p, schema, question, _ = temporal_case()
    fixed = lower_recorded_period_policy(p, schema, question)
    assert fixed
    window = next(n for n in fixed.nodes if any(e.expression.op == "row_number" for e in n.expressions))
    aggregate = next(n for n in fixed.nodes if n.kind == "aggregate")
    selected = next(n for n in fixed.nodes if n.kind == "filter" and n.inputs == [window.id])
    lag = next(e.expression for e in window.expressions if e.expression.op == "lag" and e.expression.args[0].name in {v.name for v in aggregate.expressions if v.expression.kind == "aggregate"})
    rownum = next(e for e in window.expressions if e.expression.op == "row_number")
    if fault == "reverse": next(e for e in selected.predicate.walk() if e.op == "lt").op = "gt"
    if fault == "wrong_lag": lag.args[0].name = aggregate.group_by[0]
    if fault == "wrong_latest": rownum.expression.order_by[0].descending = False
    if fault == "partial_partition": lag.partition_by = []
    if fault == "or_true": selected.predicate = E(kind="binary", op="or", args=[selected.predicate, literal(True)])
    if fault == "extra_history_filter":
        raw = next(n for n in fixed.nodes if n.kind == "filter" and n.inputs != [window.id])
        raw.predicate = E(kind="binary", op="gt", args=[col(raw.inputs[0], "reading"), literal(4)])
    if fault == "unused_correct_metric":
        metric = next(e for e in aggregate.expressions if e.expression.kind == "aggregate")
        aggregate.expressions.append(metric.model_copy(deep=True, update={"name": "unused_correct_value"}))
        metric.expression.distinct = True
    if fault in {"no_latest", "no_adjacency"}:
        def remove(expression):
            match = (fault == "no_latest" and expression.op == "eq" and any(a.kind == "column" and a.name == rownum.name for a in expression.args)
                     or fault == "no_adjacency" and expression.op == "eq" and any(a.kind == "binary" for a in expression.args))
            return literal(True) if match else expression.model_copy(deep=True, update={"args": [remove(a) for a in expression.args]})
        selected.predicate = remove(selected.predicate)
    report, _ = verify_plan(fixed, schema, question)
    assert not report.verified, fault
    assert any(d.constraint in {"time_window", "entity_grain", "grain_consistency"} for d in report.failures), [(d.constraint,d.reason) for d in report.failures]


def test_latest_row_number_bound_one_is_a_verified_equivalent():
    p, schema, question, _ = temporal_case()
    fixed = lower_recorded_period_policy(p, schema, question)
    for node in fixed.nodes:
        if node.predicate:
            for value in node.predicate.walk():
                if value.op == "eq" and any(a.kind == "column" and "position" in a.name for a in value.args): value.op = "le"
    assert verify_plan(fixed, schema, question)[0].verified


def test_unbound_previous_output_is_not_relabelled_as_current():
    p, schema, question, _ = temporal_case()
    p.nodes[-2].expressions[0].name = "previous_mean"
    for value in p.nodes[-1].predicate.args: value.name = "previous_mean"
    p.contract.fields[-1].name = "previous_mean"
    assert lower_recorded_period_policy(p, schema, question) is None


def test_recorded_change_oracle_validates_optional_metrics_without_swapping_periods(tmp_path, monkeypatch):
    from scripts import validate_live_restoration as live
    monkeypatch.setattr(live, "DIRECTORY", tmp_path)
    with sqlite3.connect(live.prepare()) as db:
        identities = dict(db.execute("SELECT restaurant_name,restaurant_id FROM Restaurants"))
        expected = db.execute(next(sql for case, _, sql in live.CASES if case == 29)).fetchall()
        rows = [{"restaurant_id": identities[name], "average_score": current} for name, current, previous in expected]
        assert live.recorded_change_answer_matches(rows, db)
        assert live.recorded_change_answer_matches([{"restaurant_name": name} for name, *_ in expected], db)
        both = [{"restaurant_name": name, "current_score": current, "previous_score": previous} for name, current, previous in expected]
        assert live.recorded_change_answer_matches(both, db)
        assert not live.recorded_change_answer_matches(rows[:-1], db)
        assert not live.recorded_change_answer_matches(rows + rows[:1], db)
        assert not live.recorded_change_answer_matches([{"restaurant_name": name, "current_score": previous, "previous_score": current} for name, current, previous in expected], db)
        assert not live.recorded_change_answer_matches([dict(row, unknown_score=5) for row in rows], db)
