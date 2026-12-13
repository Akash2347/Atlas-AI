"""Independent multi-fact results, including duplicate entity labels and NULLs."""
from copy import deepcopy
import sqlite3

import pandas as pd
import pytest
from test_atlas_v2 import (
    connector,
    execute_sql,
    frame_sources,
    plan,
    source,
    sql_schema,
)

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.reasoning.analytical_ir import (
    col,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
)
from agent.reasoning.grain_repairs import factor_entity_metrics
from agent.verification.compiled_query_verifier import verify_dataframe_artifact
from agent.verification.plan_verifier import verify_plan
from agent.verification.result_verifier import verify_result


QUESTION = "Show total reading and average weight for each group."


def source_entity_group_candidate():
    from agent.reasoning.analytical_ir import Order
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["title"]["nullable"] = False
    p = plan([source(id="fact"), source(id="owner", table="Groups"),
        Node(id="lookup", kind="join", inputs=["fact", "owner"],
             predicate=E(kind="binary", op="eq", args=[col("fact", "parent_id"), col("owner", "id")]),
             expressions=[N(name="parent_id", expression=col("fact", "parent_id")),
                          N(name="reading", expression=col("fact", "reading"))]),
        Node(id="metric", kind="aggregate", inputs=["lookup"], group_by=["owner", "owner"],
             expressions=[N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("lookup", "reading")]))]),
        Node(id="ranked", kind="sort", inputs=["metric"], limit=1,
             order_by=[Order(expression=col("metric", "mean"), descending=True)]),
        Node(id="visible", kind="project", inputs=["ranked"], expressions=[
            N(name="title", expression=col("owner", "title")), N(name="mean", expression=col("ranked", "mean"))])],
        [("title", "string"), ("mean", "number")])
    return p, schema, "Show the top 1 groups by mean reading within each title"


@pytest.fixture
def ranked_connector(tmp_path, monkeypatch):
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    path = tmp_path / "ranking.db"
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE "Groups" (id INTEGER PRIMARY KEY, title TEXT NOT NULL)')
        db.execute('CREATE TABLE "Observations" (id INTEGER PRIMARY KEY, bucket TEXT, reading REAL, parent_id INT REFERENCES "Groups"(id), recorded DATETIME)')
        for name, frame in frame_sources().items():
            frame.to_sql(name, db, if_exists="append", index=False)
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    c = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
    yield c
    c.close()


@pytest.mark.parametrize("group_tokens", [["owner", "owner"], ["owner", "lookup"]])
def test_source_node_group_is_repaired_to_inspected_entity_grain_and_ranked_per_group(ranked_connector, group_tokens):
    from agent.reasoning.tot_controller import deterministic_repair
    p, schema, question = source_entity_group_candidate()
    p.nodes[3].group_by = p.nodes[3].grain = group_tokens
    original = p.canonical()
    fixed, changed = deterministic_repair(p, verify_plan(p, schema, question)[0], schema, question)
    assert fixed and changed and p.canonical() == original
    report, _ = verify_plan(fixed, schema, question)
    assert report.verified, [(d.constraint, d.reason) for d in report.failures]
    rows = execute_sql(fixed, ranked_connector, schema)["rows"]
    assert sorted(rows, key=lambda r: r["title"]) == [{"title": "a", "mean": 5.0}, {"title": "b", "mean": None}]
    assert any(e.expression.kind == "window" for n in fixed.nodes for e in n.expressions)
    assert not any(n.limit for n in fixed.nodes)


@pytest.mark.parametrize("blocked", ["missing_key", "missing_relationship", "extra_predicate", "different_dimension", "filtered", "second_stage", "unknown_measure", "count_rows"])
def test_source_node_group_repair_never_guesses_other_grains_or_relationships(blocked):
    from agent.reasoning.grain_repairs import restore_source_entity_group
    p, schema, question = source_entity_group_candidate()
    if blocked == "missing_key": schema["sql"]["databases"]["synth"]["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    if blocked == "missing_relationship": schema["sql"]["databases"]["synth"]["relationships"] = []
    if blocked == "extra_predicate": p.nodes[2].predicate = E(kind="binary", op="and", args=[p.nodes[2].predicate, literal(True)])
    if blocked == "different_dimension": p.nodes[3].group_by.append("reading")
    if blocked == "filtered": p.nodes[2].limit = 2
    if blocked == "second_stage": p.nodes[0].kind = "output"
    if blocked == "unknown_measure": p.nodes[3].expressions[0].expression.args[0].name = "unavailable"
    if blocked == "count_rows": p.nodes[3].expressions[0].expression = E(kind="aggregate", op="count")
    _, ctx = verify_plan(p, schema)
    original = p.canonical()
    assert not restore_source_entity_group(p, ctx, question)[0]
    assert p.canonical() == original


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_declared_calendar_group_uses_only_one_inspected_date(connector, backend):
    from agent.reasoning.tot_controller import deterministic_repair
    from test_atlas_v2 import excel_schema, execute_frame
    from scripts.validate_live_restoration import monthly_answer_matches
    p = plan([source(backend=backend), Node(id="a", kind="aggregate", inputs=["s"], group_by=["period"], grain=["period"],
        expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("period", "unknown"), ("total", "number")])
    schema = sql_schema() if backend == "sql" else excel_schema()
    question = "Show monthly reading totals"
    fixed, changed = deterministic_repair(p, verify_plan(p, schema, question)[0], schema, question)
    assert fixed and changed and verify_plan(fixed, schema, question)[0].verified
    result = execute_sql(fixed, connector, schema) if backend == "sql" else execute_frame(fixed, schema)
    assert monthly_answer_matches(result["rows"], [("2025-01", 10), ("2025-02", 10)])


@pytest.mark.parametrize("blocked", ["ambiguous_dates", "undefined_period", "already_grouped", "week_start", "fiscal_metadata"])
def test_calendar_group_completion_does_not_guess_date_or_additional_dimension(blocked):
    from agent.reasoning.grain_repairs import restore_calendar_group_expression
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], group_by=["period"],
        expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))])],
        [("period", "unknown"), ("total", "number")])
    schema, question = sql_schema(), "Show monthly reading totals"
    if blocked == "ambiguous_dates": schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["another_date"] = {"type": "datetime"}
    if blocked == "undefined_period": question = "Show totals by reporting period"
    if blocked == "week_start": question = "Show weekly reading totals"
    if blocked == "fiscal_metadata": schema["verified_definitions"] = {"calendar": "Use the declared fiscal calendar."}
    if blocked == "already_grouped":
        p.nodes[-1].expressions.append(N(name="period", expression=E(kind="date", op="date_trunc", unit="month", args=[col("s", "recorded")])))
        p.nodes[-1].group_by.append("unknown_dimension")
        p.contract.fields.append(p.contract.fields[0].model_copy(update={"name": "unknown_dimension"}))
    _, ctx = verify_plan(p, schema, question)
    snapshot = p.canonical()
    assert not restore_calendar_group_expression(p, ctx, question)
    assert p.canonical() == snapshot


def threshold_lookup_candidate():
    return plan([source(),
        Node(id="a", kind="aggregate", inputs=["s"], expressions=[N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("s", "reading")]))]),
        Node(id="f", kind="filter", inputs=["a"], predicate=E(kind="binary", op="gt", args=[col("a", "mean"), literal(4)])),
        Node(id="j", kind="join", inputs=["f", "s"], predicate=E(kind="binary", op="eq", args=[col("f", "parent_id"), col("s", "id")]),
             expressions=[N(name="title", expression=col("s", "title")), N(name="mean", expression=col("f", "mean"))])],
        [("title", "string"), ("mean", "number")])


def missing_defined_metric_candidate():
    schema = sql_schema()
    schema["verified_definitions"] = {"reading": "Group reading means AVG(Observations.reading) per group."}
    p = plan([source("g", "Groups"),
        Node(id="scope", kind="filter", inputs=["g"], predicate=E(kind="binary", op="eq", args=[col("g", "title"), literal("a")])),
        Node(id="threshold", kind="filter", inputs=["scope"], predicate=E(kind="binary", op="gt", args=[col("scope", "reading"), literal(4)])),
        Node(id="answer", kind="project", inputs=["threshold"], expressions=[N(name="title", expression=col("threshold", "title"))])], [("title", "string")])
    return p, schema


@pytest.mark.parametrize("project_output", [True, False])
def test_missing_defined_metric_is_materialized_before_existing_entity_threshold(connector, project_output):
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.analytical_ir import OutputField
    p, schema = missing_defined_metric_candidate()
    if not project_output:
        p.nodes.pop()
        p.output = "threshold"
        p.contract.fields = [OutputField(name="id", dtype="integer", requirements=["r"]),
                             OutputField(name="title", dtype="string", requirements=["r"])]
    question = 'Show groups with reading above 4 and title is "a".'
    report, _ = verify_plan(p, schema, question)
    assert any(d.aggregate_binding for d in report.failures)
    fixed, changed = deterministic_repair(p, report, schema, question)
    assert fixed and changed
    assert verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector, schema)["rows"] == ([{"title": "a"}] if project_output else [{"id": 1, "title": "a"}])
    assert next(n for n in fixed.nodes if n.id == "scope").predicate == p.nodes[1].predicate
    assert len(p.nodes) == (4 if project_output else 3)


@pytest.mark.parametrize("blocked", ["no_fk", "alternative_fk", "conditional", "time", "unbound", "different_column"])
def test_missing_defined_metric_refuses_unproved_scope_or_binding(blocked):
    from agent.reasoning.grain_repairs import materialize_bound_threshold_metric
    p, schema = missing_defined_metric_candidate()
    question = "Show groups with reading above 4."
    if blocked == "no_fk": schema["sql"]["databases"]["synth"]["relationships"] = []
    if blocked == "alternative_fk": schema["sql"]["databases"]["synth"]["relationships"].append(
        {"from_table": "Observations", "from_columns": ["id"], "to_table": "Groups", "to_columns": ["id"]})
    if blocked == "conditional": schema["verified_definitions"]["reading"] += " Only values above 2 are included."
    if blocked == "time": question = "Show groups with monthly reading above 4."
    if blocked == "unbound": schema["verified_definitions"] = {}
    if blocked == "different_column": p.nodes[2].predicate.args[0].name = "unbound_value"
    report, ctx = verify_plan(p, schema, question)
    snapshot = p.canonical()
    assert not materialize_bound_threshold_metric(p, schema, ctx, report, question)
    assert p.canonical() == snapshot


def test_missing_entity_lookup_group_is_repaired_from_complete_inspected_key(connector):
    from agent.reasoning.tot_controller import deterministic_repair
    p, schema, question = threshold_lookup_candidate(), sql_schema(), "Show groups with mean reading above 4."
    report, _ = verify_plan(p, schema, question)
    assert not report.verified
    fixed, changed = deterministic_repair(p, report, schema, question)
    assert fixed and changed
    assert verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector, schema)["rows"] == [{"title": "a", "mean": 5.0}]
    assert not p.nodes[1].group_by


@pytest.mark.parametrize("projection_tail", [False, True])
def test_declared_contract_identity_is_exposed_without_relaxing_unique_grain(connector, projection_tail):
    from agent.reasoning.tot_controller import deterministic_repair
    p, schema = threshold_lookup_candidate(), sql_schema()
    p.nodes[1].group_by = p.nodes[1].grain = ["parent_id"]
    p.nodes[1].expressions.append(N(name="parent_id", expression=col("s", "parent_id")))
    p.nodes[-1].expressions = [N(name="title", expression=col("s", "title"))]
    p.contract.fields = [p.contract.fields[0]]
    p.contract.grain = ["parent_id"]
    p.contract.unique_grain = not projection_tail
    if projection_tail:
        p.nodes[-1].expressions.append(N(name="parent_id", expression=col("f", "parent_id")))
        p.nodes.append(Node(id="tail", kind="project", inputs=["j"], expressions=[N(name="title", expression=col("j", "title"))], requirements=["r"]))
        p.output = "tail"
    question = "Show groups with mean reading above 4."
    report, _ = verify_plan(p, schema, question)
    fixed, changed = deterministic_repair(p, report, schema, question)
    assert fixed and changed and verify_plan(fixed, schema, question)[0].verified
    assert fixed.contract.grain == ["parent_id"] and fixed.contract.unique_grain == (not projection_tail)
    assert {f.name for f in fixed.contract.fields} == {"title", "parent_id"}
    assert execute_sql(fixed, connector, schema)["rows"] == [{"title": "a", "parent_id": 1}]


@pytest.mark.parametrize("grain", ["unknown_key", "mean"])
def test_contract_identity_repair_never_certifies_unknown_or_nonunique_fields(grain):
    from agent.reasoning.tot_controller import deterministic_repair
    p, schema = threshold_lookup_candidate(), sql_schema()
    p.nodes[1].group_by = p.nodes[1].grain = ["parent_id"]
    p.nodes[1].expressions.append(N(name="parent_id", expression=col("s", "parent_id")))
    p.contract.grain, p.contract.unique_grain = [grain], True
    question = "Show groups with mean reading above 4."
    fixed, _ = deterministic_repair(p, verify_plan(p, schema, question)[0], schema, question)
    checked = fixed or p
    assert checked.contract.grain == [grain] and checked.contract.unique_grain
    assert not verify_plan(checked, schema, question)[0].verified


@pytest.mark.parametrize("blocked", ["no_fk", "global", "extra_on", "different_grain", "unknown_entity"])
def test_missing_lookup_grain_never_guesses_a_relationship_or_global_scope(blocked):
    from agent.reasoning.grain_repairs import restore_declared_entity_join_grain
    p, schema, question = threshold_lookup_candidate(), sql_schema(), "Show groups with mean reading above 4."
    if blocked == "no_fk": schema["sql"]["databases"]["synth"]["relationships"] = []
    if blocked == "global": question = "Show groups with mean reading above the overall average."
    if blocked == "unknown_entity": question = "Show unknown entities with mean reading above 4."
    if blocked == "different_grain": p.nodes[1].group_by = ["bucket"]
    if blocked == "extra_on": p.nodes[-1].predicate = E(kind="binary", op="and", args=[p.nodes[-1].predicate,
        E(kind="binary", op="gt", args=[col("f", "mean"), literal(6)])])
    assert not restore_declared_entity_join_grain(p, schema, question)
    assert not any(n.name == "parent_id" for n in p.nodes[1].expressions)


def candidate(backend="sql"):
    p = plan([source("g", "Groups", backend), source(backend=backend), source("t", "Adjustments", backend),
        Node(id="j", kind="join", inputs=["g", "s"], predicate=E(kind="binary", op="eq", args=[col("g", "id"), col("s", "parent_id")]),
            expressions=[N(name="key", expression=col("g", "id")), N(name="title", expression=col("g", "title")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="k", kind="join", inputs=["j", "t"], predicate=E(kind="binary", op="eq", args=[col("j", "key"), col("t", "parent_id")]),
            expressions=[N(name="key", expression=col("j", "key")), N(name="title", expression=col("j", "title")),
                         N(name="reading", expression=col("j", "reading")), N(name="weight", expression=col("t", "weight"))]),
        Node(id="a", kind="aggregate", inputs=["k"], group_by=["key", "title"], grain=["key", "title"], expressions=[
            N(name="key", expression=col("k", "key")), N(name="title", expression=col("k", "title")),
            N(name="total", expression=E(kind="aggregate", op="sum", args=[col("k", "reading")])),
            N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("k", "weight")]))]),
        Node(id="o", kind="project", inputs=["a"], expressions=[N(name=name, expression=col("a", name)) for name in ("title", "total", "mean")])],
        [("title", "string"), ("total", "number"), ("mean", "number")])
    schema = sql_schema()
    database = schema["sql"]["databases"]["synth"]
    database["tables"]["Adjustments"] = {"columns": {
        "entry": {"type": "integer", "primary_key": True, "nullable": False},
        "parent_id": {"type": "integer"}, "weight": {"type": "real"}}}
    database["relationships"].append({"from_table": "Adjustments", "from_columns": ["parent_id"], "to_table": "Groups", "to_columns": ["id"]})
    if backend == "excel":
        schema = {"sql": {"databases": {}}, "excel": {name: {"columns": info["columns"]} for name, info in database["tables"].items()},
                  "verified_relationships": [{"left": {"source": {"kind": "excel", "source_id": r["from_table"], "table": r["from_table"]}, "columns": r["from_columns"]},
                      "right": {"source": {"kind": "excel", "source_id": r["to_table"], "table": r["to_table"]}, "columns": r["to_columns"]}}
                      for r in database["relationships"]]}
    return p, schema


def preaggregated_candidate(backend="sql"):
    _, schema = candidate(backend)
    p = plan([source(backend=backend), source("t", "Adjustments", backend),
        Node(id="a", kind="aggregate", inputs=["s"], group_by=["parent"], grain=["parent"], expressions=[
            N(name="parent", expression=col("s", "parent_id")), N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")]))]),
        Node(id="b", kind="aggregate", inputs=["t"], group_by=["parent"], grain=["parent"], expressions=[
            N(name="parent", expression=col("t", "parent_id")), N(name="mean", expression=E(kind="aggregate", op="avg", args=[col("t", "weight")]))]),
        Node(id="j", kind="join", inputs=["a", "b"], predicate=E(kind="binary", op="eq", args=[col("a", "parent"), col("b", "parent")]),
            expressions=[N(name="key", expression=col("a", "parent")), N(name="total", expression=col("a", "total")), N(name="mean", expression=col("b", "mean"))])],
        [("key", "integer"), ("total", "number"), ("mean", "number")])
    return p, schema


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_schema_bound_presence_and_absence_uses_verified_membership_without_reasoning(connector, tmp_path, backend):
    from agent.reasoning.engine import ReasoningEngine
    _, schema = candidate(backend)
    frames = frame_sources()
    frames["Adjustments"] = pd.DataFrame({"entry": [1], "parent_id": [1], "weight": [4.0]})
    if backend == "sql":
        with sqlite3.connect(tmp_path / "synthetic.db") as connection:
            connection.executescript("CREATE TABLE Adjustments(entry INTEGER PRIMARY KEY,parent_id INT REFERENCES Groups(id),weight REAL); INSERT INTO Adjustments VALUES (1,1,4);")
        schema["sql"]["databases"]["synth"].update(connector.get_schema_metadata())
    class NoReasoning:
        def generate_analysis(self, *args):
            raise AssertionError("A fully bound membership operation needs no model interpretation")
    selected, result, metrics = ReasoningEngine(NoReasoning()).run("Find groups that have observations but no recorded adjustments.", schema,
        {"synth": connector} if backend == "sql" else {}, frames if backend == "excel" else {})
    assert result["verification"]["status"] == "VERIFIED" and result["rows"] == [{"id": 2}]
    assert metrics["reasoning_model_calls"] == 0 and metrics["planning_strategy"] == "presence_absence"
    assert {n.join_type for n in selected.nodes if n.kind == "join"} == {"semi", "anti"}


@pytest.mark.parametrize("blocked", ["history", "missing_fk", "ambiguous_fk", "no_key", "unknown_source", "extra_filter", "ambiguous_source", "same_source"])
def test_membership_operator_never_guesses_sources_relationships_or_omits_constraints(blocked):
    from agent.reasoning.deterministic_planner import resolve_deterministic
    _, schema = candidate()
    question, history = "Find groups that have observations but no recorded adjustments.", []
    database = schema["sql"]["databases"]["synth"]
    if blocked == "history": history = [{"role": "user", "content": "Use the earlier time window"}]
    if blocked == "missing_fk": database["relationships"].pop()
    if blocked == "ambiguous_fk": database["relationships"].append({"from_table": "Adjustments", "from_columns": ["entry"], "to_table": "Groups", "to_columns": ["id"]})
    if blocked == "no_key": database["tables"]["Groups"]["columns"]["id"]["primary_key"] = False
    if blocked == "unknown_source": question = "Find groups that have observations but no unknown records."
    if blocked == "extra_filter": question = "Find groups that have observations but no adjustments where weight exceeds 4."
    if blocked == "ambiguous_source": database["tables"]["Another"] = {**database["tables"]["Adjustments"], "name": "Adjustments"}
    if blocked == "same_source": question = "Find groups that have observations but no observations."
    assert resolve_deterministic(question, schema, history).plan is None


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("owner_present", [False, True])
def test_preaggregated_facts_use_inspected_parent_domain_without_inventing_direct_relationship(connector, tmp_path, backend, owner_present):
    p, schema = preaggregated_candidate(backend)
    if owner_present:
        p.nodes.append(source("g", "Groups", backend))
    snapshot = deepcopy(schema)
    fixed = factor_entity_metrics(p, schema, QUESTION)
    assert fixed and verify_plan(fixed, schema, QUESTION)[0].verified
    assert schema == snapshot
    if backend == "sql":
        with sqlite3.connect(tmp_path / "synthetic.db") as connection:
            connection.executescript("CREATE TABLE Adjustments(entry INTEGER PRIMARY KEY,parent_id INT REFERENCES Groups(id),weight REAL); INSERT INTO Adjustments VALUES (1,1,2),(2,1,6),(3,2,4);")
        schema["sql"]["databases"]["synth"].update(connector.get_schema_metadata())
        assert verify_plan(fixed, schema, QUESTION)[0].verified
        result = execute_sql(fixed, connector, schema)
    else:
        frames = frame_sources()
        frames["Adjustments"] = pd.DataFrame({"entry": [1, 2, 3], "parent_id": [1, 1, 2], "weight": [2.0, 6.0, 4.0]})
        artifact = DataFrameCompiler().compile(fixed, schema, question=QUESTION)
        verify_dataframe_artifact(artifact, fixed, schema, question=QUESTION)
        result = verify_result(fixed, DataFrameCompiler().execute(artifact, frames, schema, question=QUESTION))
    assert sorted((r["key"], r["total"], r["mean"]) for r in result["rows"]) == [(1, 10, 4), (2, None, 4), (3, None, None)]


@pytest.mark.parametrize("blocked", ["missing_fk", "ambiguous_fk", "extra_on", "conditional", "unknown_definition", "unknown_requirement", "disconnected_operation"])
def test_shared_parent_repair_retains_relationship_and_requirement_safeguards(blocked):
    p, schema = preaggregated_candidate()
    question = QUESTION
    if blocked == "missing_fk": schema["sql"]["databases"]["synth"]["relationships"].pop()
    if blocked == "ambiguous_fk": schema["sql"]["databases"]["synth"]["relationships"].append(
        {"from_table": "Adjustments", "from_columns": ["entry"], "to_table": "Groups", "to_columns": ["id"]})
    if blocked == "extra_on": p.nodes[-1].predicate = E(kind="binary", op="and", args=[p.nodes[-1].predicate,
        E(kind="binary", op="gt", args=[col("a", "total"), literal(4)])])
    if blocked == "conditional": question += " Only groups where total exceeds 4."
    if blocked == "unknown_definition": p.nodes[-1].definitions = ["unproved_rule"]
    if blocked == "unknown_requirement": p.nodes[-1].requirements = ["unknown_requirement"]
    if blocked == "disconnected_operation": p.nodes.append(Node(id="extra", kind="aggregate", inputs=["s"],
        expressions=[N(name="unrequested", expression=E(kind="aggregate", op="max", args=[col("s", "reading")]))]))
    assert factor_entity_metrics(p, schema, question) is None


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_independent_metrics_preserve_entity_domain_without_fanout(connector, tmp_path, backend):
    p, schema = candidate(backend)
    report, _ = verify_plan(p, schema, QUESTION)
    assert not report.verified and any(d.constraint == "join_cardinality" for d in report.failures)
    fixed = factor_entity_metrics(p, schema, QUESTION)
    assert fixed and verify_plan(fixed, schema, QUESTION)[0].verified
    frames = frame_sources()
    frames["Groups"]["title"] = ["same", "same", "empty"]
    frames["Adjustments"] = pd.DataFrame({"entry": [1, 2, 3], "parent_id": [1, 1, 2], "weight": [2.0, 6.0, 4.0]})
    if backend == "sql":
        # Fixture setup uses its disposable path; the application connector stays read-only.
        with sqlite3.connect(tmp_path / "synthetic.db") as connection:
            connection.execute("UPDATE Groups SET title='same' WHERE id IN (1,2)")
            connection.execute("UPDATE Groups SET title='empty' WHERE id=3")
            connection.execute("CREATE TABLE Adjustments(entry INTEGER PRIMARY KEY,parent_id INT REFERENCES Groups(id),weight REAL)")
            connection.execute("INSERT INTO Adjustments VALUES (1,1,2),(2,1,6),(3,2,4)")
        schema["sql"]["databases"]["synth"].update(connector.get_schema_metadata())
        assert verify_plan(fixed, schema, QUESTION)[0].verified
        result = execute_sql(fixed, connector, schema)
    else:
        artifact = DataFrameCompiler().compile(fixed, schema, question=QUESTION)
        verify_dataframe_artifact(artifact, fixed, schema, question=QUESTION)
        result = verify_result(fixed, DataFrameCompiler().execute(artifact, frames, schema, question=QUESTION))
    rows = [(r["title"], r["total"], r["mean"]) for r in result["rows"]]
    assert len(rows) == 3
    assert ("same", 10, 4) in rows and ("same", None, 4) in rows and ("empty", None, None) in rows
    # The input proposal is preserved for traceability/backtracking.
    assert p.nodes[-2].expressions[-2].expression.op == "sum"


@pytest.mark.parametrize("blocked", ["missing_fk", "ambiguous_fk", "distinct", "filter", "extra_on", "extra_equality", "different_grain", "count", "conditional"])
def test_factorization_refuses_unknown_or_nonseparable_semantics(blocked):
    p, schema = candidate()
    if blocked == "missing_fk": schema["sql"]["databases"]["synth"]["relationships"].pop()
    if blocked == "ambiguous_fk": schema["sql"]["databases"]["synth"]["relationships"].append(
        {"from_table": "Adjustments", "from_columns": ["entry"], "to_table": "Groups", "to_columns": ["id"]})
    if blocked == "distinct": p.nodes[3].duplicates = "distinct"
    if blocked == "filter": p.nodes.append(Node(id="f", kind="filter", inputs=["o"], predicate=E(kind="binary", op="gt", args=[col("o", "total"), literal(5)])))
    if blocked == "extra_on": p.nodes[4].predicate = E(kind="binary", op="and", args=[p.nodes[4].predicate, E(kind="binary", op="gt", args=[col("t", "weight"), literal(2)])])
    if blocked == "extra_equality": p.nodes[4].predicate = E(kind="binary", op="and", args=[p.nodes[4].predicate,
        E(kind="binary", op="eq", args=[col("j", "key"), col("t", "entry")])])
    if blocked == "different_grain": p.nodes[5].expressions[1].expression = col("s", "bucket")
    if blocked == "count": p.nodes[5].expressions[-2].expression.op = "count"
    before = deepcopy(p)
    question = QUESTION.rstrip(".") + " with adjustments." if blocked == "conditional" else QUESTION
    assert factor_entity_metrics(p, schema, question) is None
    assert p == before


def test_full_reasoning_path_repairs_independent_metrics_without_model_regeneration():
    from agent.reasoning.engine import ReasoningEngine
    from test_atlas_v2 import associated_model_json
    p, schema = candidate("excel")
    frames = frame_sources()
    frames["Adjustments"] = pd.DataFrame({"entry": [1, 2, 3], "parent_id": [1, 1, 2], "weight": [2.0, 6.0, 4.0]})
    class Provider:
        calls = 0
        def generate_analysis(self, system, payload, output_schema):
            self.calls += 1
            assert self.calls == 1, "The verified local repair must avoid model regeneration"
            return associated_model_json(p, payload)
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run(QUESTION, schema, {}, frames)
    assert result["verification"]["status"] == "VERIFIED", result
    assert provider.calls == metrics["reasoning_model_calls"] == 1
    assert metrics["repair_attempts"] == 1
    assert {r["title"]: (r["total"], r["mean"]) for r in result["rows"]} == {"a": (10, 4), "b": (None, 4), "c": (None, None)}


@pytest.mark.parametrize("backend", ["sql", "excel"])
@pytest.mark.parametrize("requirement_kind", ["output", "metric"])
def test_ranked_entity_metric_can_restore_one_missing_grain_and_label_lookup(connector, backend, requirement_kind):
    from agent.reasoning.analytical_ir import Order
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.reasoning.grain_repairs import restore_ranked_entity_grain
    from test_atlas_v2 import excel_schema, execute_frame
    p = plan([source(backend=backend), source("g", "Groups", backend),
        Node(id="j", kind="join", inputs=["s", "g"], predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
             expressions=[N(name="key", expression=col("s", "parent_id")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], expressions=[N(name="score", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], limit=1, order_by=[Order(expression=col("a", "score"), descending=True)],
             expressions=[N(name="score", expression=col("a", "score"))]),
        Node(id="o", kind="project", inputs=["rank"], expressions=[N(name="title", expression=col("g", "title")), N(name="score", expression=col("rank", "score"))])],
        [("title", "string"), ("score", "number")])
    p.requirements[0].kind = requirement_kind
    schema = sql_schema() if backend == "sql" else excel_schema()
    if backend == "excel":
        schema["verified_relationships"] = [{"left": {"source": p.nodes[0].source.model_dump(), "columns": ["parent_id"]},
                                              "right": {"source": p.nodes[1].source.model_dump(), "columns": ["id"]}}]
    question = "Show top 1 groups by mean reading"
    report, ctx = verify_plan(p, schema, question)
    assert not report.verified
    before = p.canonical()
    assert restore_ranked_entity_grain(p, ctx, question + " compared with the global mean") == (set(), set())
    assert p.canonical() == before
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert fixed and verify_plan(fixed, schema, question)[0].verified
    result = execute_sql(fixed, connector, schema) if backend == "sql" else execute_frame(fixed, schema)
    assert result["rows"] == [{"title": "a", "score": 5}]


@pytest.mark.parametrize("progress", [False, True])
def test_tot_stops_regenerating_unchanged_rejected_operations(progress):
    from agent.reasoning.tot_controller import ToTController
    from agent.runtime.execution_budget import ExecutionBudget
    from test_atlas_v2 import grouped
    p = grouped()
    p.nodes[-1].group_by = p.nodes[-1].grain = ["absent"]
    budget = ExecutionBudget(max_reasoning_calls=3, reasoning_calls=1)
    calls = []
    def alternative(previous, failures):
        calls.append(previous.fingerprint())
        budget.consume("reasoning")
        candidate = previous.model_copy(deep=True)
        if progress:
            candidate.nodes[-1].group_by = candidate.nodes[-1].grain = ["bucket"]
        next(field for field in candidate.contract.fields if field.name == "total").dtype = "unknown"
        return candidate
    result = ToTController().search(p, sql_schema(), budget, alternative=alternative)
    assert result.report.verified == progress
    assert len(calls) == 1 and budget.reasoning_calls == 2
    assert any(record.get("failure_reason") == "NO_VERIFICATION_PROGRESS" for record in result.candidates) != progress


def test_metric_requirement_can_cover_a_schema_proven_entity_label(connector):
    from agent.reasoning.analytical_ir import Order
    from agent.reasoning.tot_controller import deterministic_repair
    p = plan([source(), source("g", "Groups"),
        Node(id="j", kind="join", inputs=["s", "g"], predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
             expressions=[N(name="key", expression=col("g", "id")), N(name="reading", expression=col("s", "reading"))]),
        Node(id="a", kind="aggregate", inputs=["j"], group_by=["key"], grain=["key"], expressions=[
            N(name="key", expression=col("j", "key")), N(name="score", expression=E(kind="aggregate", op="avg", args=[col("j", "reading")]))]),
        Node(id="rank", kind="sort", inputs=["a"], order_by=[Order(expression=col("a", "score"), descending=True)], limit=1)],
        [("key", "integer"), ("title", "string"), ("score", "number")])
    p.requirements[0].kind = "metric"
    schema, question = sql_schema(), "Show top 1 groups by mean reading"
    report, _ = verify_plan(p, schema, question)
    assert not report.verified
    fixed, _ = deterministic_repair(p, report, schema, question)
    assert fixed and verify_plan(fixed, schema, question)[0].verified
    assert execute_sql(fixed, connector, schema)["rows"] == [{"key": 1, "title": "a", "score": 5}]
