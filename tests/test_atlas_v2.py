"""Independent synthetic analytical results; no production vocabulary or local model."""
import copy
import json
import sqlite3

import pandas as pd
import pytest

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
    Order,
    OutputContract,
    OutputField,
    Requirement,
    SourceReference,
)
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.requirements import deterministic_plan
from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import BudgetExceeded, ExecutionBudget
from agent.runtime.reasoning_cache import ReasoningCache
from agent.verification.compiled_query_verifier import (
    verify_dataframe_artifact,
    verify_sql_artifact,
)
from agent.verification.plan_verifier import verify_plan
from agent.verification.result_verifier import ResultVerificationError, verify_result
from connectors.sqlalchemy_connector import SQLAlchemyConnector


def sql_schema(dialect="sqlite"):
    return {"sql": {"databases": {"synth": {"dialect": dialect, "parameter_style": "named",
        "tables": {
            "Observations": {"name": "Observations", "columns": {
                "id": {"type": "integer", "primary_key": True, "nullable": False},
                "bucket": {"type": "text"}, "reading": {"type": "real"},
                "parent_id": {"type": "integer"}, "recorded": {"type": "datetime"}}},
            "Groups": {"name": "Groups", "columns": {
                "id": {"type": "integer", "primary_key": True, "nullable": False},
                "title": {"type": "text"}}}},
        "relationships": [{"from_table": "Observations", "from_columns": ["parent_id"],
                            "to_table": "Groups", "to_columns": ["id"]}]}}}, "excel": {}}


def frame_sources():
    return {"Observations": pd.DataFrame({"id": [1, 2, 3, 4], "bucket": ["x", "x", "y", None],
        "reading": [4.0, 6.0, None, 10.0], "parent_id": [1, 1, 2, None],
        "recorded": pd.to_datetime(["2025-01-01", "2025-01-03", "2025-02-01", "2025-02-02"])}),
        "Groups": pd.DataFrame({"id": [1, 2, 3], "title": ["a", "b", "c"]})}


def excel_schema():
    schema = sql_schema()
    # Spreadsheet key metadata is deliberately NOT inferred from sample values.
    return {"sql": {"databases": {}}, "excel": {
        name: {"columns": info["columns"]} for name, info in schema["sql"]["databases"]["synth"]["tables"].items()}}


def source(id="s", table="Observations", backend="sql"):
    return Node(id=id, kind="source", source=SourceReference(kind=backend, source_id="synth" if backend == "sql" else table, table=table))


def plan(nodes, fields, *, output=None, requirements=None, grain=None, unique=False):
    for n in nodes:
        if n.kind != "source":
            n.requirements = ["r"]
    return AnalyticalPlan(requirements=requirements or [Requirement(id="r", kind="output", text="analysis", evidence="analysis")],
        nodes=nodes, output=output or nodes[-1].id,
        contract=OutputContract(fields=[OutputField(name=name, dtype=dtype, requirements=["r"]) for name, dtype in fields],
                                grain=grain or [], unique_grain=unique))


def grouped(backend="sql"):
    return plan([source(backend=backend), Node(id="a", kind="aggregate", inputs=["s"], group_by=["bucket"], grain=["bucket"],
        expressions=[N(name="bucket", expression=col("s", "bucket")),
                     N(name="total", expression=E(kind="aggregate", op="sum", args=[col("s", "reading")])),
                     N(name="records", expression=E(kind="aggregate", op="count"))])],
        [("bucket", "string"), ("total", "number"), ("records", "integer")], grain=["bucket"], unique=True)


def associated_model_json(p, request):
    """Model fixtures echo provenance from the current canonical extraction context."""
    context = json.loads(request)
    payload = p.model_dump(mode="json") if hasattr(p, "model_dump") else copy.deepcopy(p)
    payload["version"] = "2.1"
    payload["question_clauses"] = context["clauses"]
    for requirement in payload["requirements"]:
        requirement["source_clause_ids"] = [c["id"] for c in context["clauses"]]
    return json.dumps(payload)


@pytest.fixture
def connector(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.db"
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE "Groups" (id INTEGER PRIMARY KEY, title TEXT)')
    db.execute('CREATE TABLE "Observations" (id INTEGER PRIMARY KEY, bucket TEXT, reading REAL, parent_id INT REFERENCES "Groups"(id), recorded DATETIME)')
    for name, frame in frame_sources().items():
        frame.to_sql(name, db, if_exists="append", index=False)
    db.close()
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    c = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synth")
    yield c
    c.close()


def execute_sql(p, connector, schema=None):
    from execution.sql_executor import SQLExecutor
    schema = schema or sql_schema()
    report, _ = verify_plan(p, schema)
    assert report.verified, report.model_dump()
    artifact = SQLCompiler().compile(p, schema)
    verify_sql_artifact(artifact, p, schema)
    result = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["synth"])
    return verify_result(p, result)


def execute_frame(p, schema=None):
    schema = schema or excel_schema()
    report, _ = verify_plan(p, schema)
    assert report.verified, report.model_dump()
    a = DataFrameCompiler().compile(p, schema)
    verify_dataframe_artifact(a, p, schema)
    return verify_result(p, DataFrameCompiler().execute(a, frame_sources(), schema))


def test_deterministic_count_and_sum_no_model(connector):
    class Never:
        def generate_analysis(self, *args):
            raise AssertionError("Unexpected model call")
    engine = ReasoningEngine(Never())
    _, result, metrics = engine.run("count rows in Observations", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"count": 4}]
    assert metrics["model_calls"] == 0
    assert metrics["workflow_state"] == "COMPLETED"
    _, result, _ = engine.run("sum reading from Observations", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"sum_reading": 20}]


def test_grouped_sql_and_dataframe_equal(connector):
    sql = execute_sql(grouped(), connector)["rows"]
    excel = execute_frame(grouped("excel"))["rows"]
    expected = {"x": (10, 2), "y": (None, 1), None: (10, 1)}
    for rows in (sql, excel):
        assert {r["bucket"]: (r["total"], r["records"]) for r in rows} == expected


@pytest.mark.parametrize("name", ["Unseen relation", "attribute_%_unfamiliar", "select"])
def test_dynamic_unknown_names_are_never_invented(name):
    p = grouped()
    p.nodes[0].source.table = name
    assert not verify_plan(p, sql_schema())[0].verified
    p = grouped()
    p.nodes[1].expressions[1].expression.args[0].name = name
    assert not verify_plan(p, sql_schema())[0].verified


def test_cycle_and_invalid_dependency_rejected():
    p = grouped().model_dump()
    p["nodes"][0]["inputs"] = ["a"]
    with pytest.raises(ValueError, match="cycle"):
        AnalyticalPlan.model_validate(p)
    p["nodes"][0]["inputs"] = ["absent"]
    with pytest.raises(ValueError, match="Unknown dependency"):
        AnalyticalPlan.model_validate(p)


def test_sql_ast_tampering_and_parameters(connector):
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="eq", args=[col("s", "bucket"), literal("x' OR 1=1 --")])),
              Node(id="o", kind="output", inputs=["f"], expressions=[N(name="bucket", expression=col("f", "bucket"))])], [("bucket", "string")])
    artifact = SQLCompiler().compile(p, sql_schema())
    assert "OR 1=1" not in artifact.query.sql
    assert artifact.query.parameters == ["x' OR 1=1 --"]
    assert execute_sql(p, connector)["rows"] == []
    artifact.query.sql += " LIMIT 1"
    with pytest.raises(ValueError):
        verify_sql_artifact(artifact, p, sql_schema())


def test_invalid_grain_and_omitted_requirements():
    p = grouped()
    p.nodes[1].grain = []
    assert any(d.constraint == "grain_consistency" for d in verify_plan(p, sql_schema())[0].failures)
    p = grouped()
    p.requirements.append(Requirement(id="missing", kind="metric", text="other metric", evidence="other metric"))
    assert not verify_plan(p, sql_schema())[0].verified


def test_deterministic_targeted_repair():
    p = grouped()
    p.nodes[1].expressions[1].expression.args[0].name = "READING"
    outcome = ToTController().search(p, sql_schema(), ExecutionBudget())
    assert outcome.report.verified
    assert outcome.repairs == 1 and outcome.branches == 0
    assert outcome.candidates[-1]["parent"] == p.fingerprint()


def test_cache_invalidates_schema_authorization_and_never_caches_rows(connector):
    engine = ReasoningEngine(object())
    args = ("count rows in Observations", sql_schema(), {"synth": connector}, {})
    assert engine.run(*args, authorization="one")[2]["cache_hits"] == 0
    assert engine.run(*args, authorization="one")[2]["cache_hits"] == 2
    assert engine.run(*args, authorization="two")[2]["cache_hits"] == 0
    changed = sql_schema()
    changed["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["reading"]["type"] = "text"
    assert engine.run(args[0], changed, args[2], {}, authorization="one")[2]["cache_hits"] == 0


def test_budgets_and_expiry():
    budget = ExecutionBudget(max_reasoning_calls=1, max_sql_calls=1)
    budget.consume(); budget.consume("sql")
    with pytest.raises(BudgetExceeded):
        budget.consume()
    with pytest.raises(BudgetExceeded):
        budget.consume("sql")
    cache = ReasoningCache(ttl=0)
    cache.put("key", grouped())
    assert cache.get("key") is None


@pytest.mark.parametrize("dialect", ["mysql", "mssql", "sqlite", "postgresql", "duckdb"])
def test_dialect_render_and_security(dialect):
    p = grouped()
    schema = sql_schema(dialect)
    artifact = SQLCompiler().compile(p, schema)
    assert verify_sql_artifact(artifact, p, schema)


def test_unsupported_full_outer_join_mysql():
    p = plan([source(), source("g", "Groups"), Node(id="j", kind="join", inputs=["s", "g"], join_type="full",
         predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
         expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    report, _ = verify_plan(p, sql_schema("mysql"))
    assert not report.verified
    assert any(d.constraint == "backend_capability" for d in report.failures)


def test_result_type_and_unique_grain_rejected():
    p = grouped()
    with pytest.raises(ResultVerificationError):
        verify_result(p, {"rows": [{"bucket": "x", "total": "bad", "records": 1}], "row_count": 1})
    row = {"bucket": "x", "total": 4, "records": 1}
    with pytest.raises(ResultVerificationError):
        verify_result(p, {"rows": [row, row], "row_count": 2})


def join_plan(join_type="inner", backend="sql", reverse=False):
    left, right = ("g", "s") if reverse else ("s", "g")
    first_col = "id" if reverse else "id"
    return plan([source(backend=backend), source("g", "Groups", backend), Node(id="j", kind="join", inputs=[left, right],
        join_type=join_type, predicate=E(kind="binary", op="eq", args=[col("s", "parent_id"), col("g", "id")]),
        expressions=[N(name="id", expression=col(left, first_col))] + ([] if join_type in {"semi", "anti"} else
                     [N(name="title", expression=col("g", "title"))]))],
        [("id", "integer")] + ([] if join_type in {"semi", "anti"} else [("title", "string")]))


def relational_excel_schema():
    from metadata.business_metadata import apply_metadata, BusinessMetadata
    metadata = {"definitions": {}, "relationships": [{
        "left": {"source": {"kind": "excel", "source_id": "Observations", "table": "Observations"}, "columns": ["parent_id"]},
        "right": {"source": {"kind": "excel", "source_id": "Groups", "table": "Groups"}, "columns": ["id"]}}], "keys": [
        {"source": {"kind": "excel", "source_id": "Groups", "table": "Groups"}, "columns": ["id"]}]}
    return apply_metadata(excel_schema(), {"version": 1, "metadata": metadata}, frame_sources())


@pytest.mark.parametrize("kind,expected", [("inner", [1, 2, 3]), ("left", [1, 2, 3, 4]),
    ("right", [None, 1, 2, 3]), ("full", [None, 1, 2, 3, 4]), ("semi", [1, 2, 3]), ("anti", [4])])
def test_join_semantics_and_null_keys(kind, expected, connector):
    for backend in ("sql", "excel"):
        p = join_plan(kind, backend)
        result = execute_sql(p, connector) if backend == "sql" else execute_frame(p, relational_excel_schema())
        assert sorted([r["id"] for r in result["rows"]], key=lambda x: -1 if x is None else x) == expected


def test_missing_parent_entities_are_preserved(connector):
    p = join_plan("anti", reverse=True)
    p.requirements[0].kind = "missing"
    assert execute_sql(p, connector)["rows"] == [{"id": 3}]
    p = join_plan("anti", "excel", reverse=True)
    p.requirements[0].kind = "missing"
    assert execute_frame(p, relational_excel_schema())["rows"] == [{"id": 3}]


def test_join_fanout_is_rejected_before_aggregation():
    p = join_plan("left", reverse=True)
    # SUM(parent id) after 1:N joining children multiplies parent records.
    p.nodes.append(Node(id="a", kind="aggregate", inputs=["j"], requirements=["r"],
                        expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("j", "id")]))]))
    p.output = "a"
    p.contract = OutputContract(fields=[OutputField(name="total", dtype="number", requirements=["r"])])
    report, _ = verify_plan(p, sql_schema())
    assert any(d.constraint == "join_cardinality" for d in report.failures)


def test_join_relationship_and_cardinality_cannot_be_invented():
    p = join_plan()
    p.nodes[-1].predicate.args[0].name = "id"
    assert any(d.constraint == "join_relationship" for d in verify_plan(p, sql_schema())[0].failures)
    p = join_plan()
    p.nodes[-1].cardinality = "one_to_one"
    assert any(d.constraint == "join_cardinality" for d in verify_plan(p, sql_schema())[0].failures)


def test_derived_arithmetic_with_explicit_definition(connector):
    from agent.reasoning.analytical_ir import Definition
    p = grouped()
    p.definitions = [Definition(id="d", text="Divide total by records", evidence="Divide total by records", origin="question")]
    p.requirements[0].evidence = "Divide total by records"
    p.nodes.append(Node(id="d", kind="derive", inputs=["a"], requirements=["r"], definitions=["d"], expressions=[
        N(name="bucket", expression=col("a", "bucket")), N(name="ratio", expression=E(kind="binary", op="div", args=[col("a", "total"), col("a", "records")]))]))
    p.output = "d"
    p.contract = OutputContract(fields=[OutputField(name="bucket", dtype="string", requirements=["r"]),
                                        OutputField(name="ratio", dtype="number", requirements=["r"])])
    report, _ = verify_plan(p, sql_schema(), "Divide total by records")
    assert report.verified
    artifact = SQLCompiler().compile(p, sql_schema(), question="Divide total by records")
    from execution.sql_executor import SQLExecutor
    rows = SQLExecutor(connector).execute(artifact.query, schema=sql_schema()["sql"]["databases"]["synth"])["rows"]
    assert {r["bucket"]: r["ratio"] for r in rows} == {"x": 5, "y": None, None: 10}


def test_date_filter_sort_limit_and_window_parity(connector):
    def make(backend):
        return plan([source(backend=backend), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="ge", args=[col("s", "recorded"), literal("2025-01-02")])),
            Node(id="w", kind="project", inputs=["f"], expressions=[N(name="id", expression=col("f", "id")),
                N(name="running", expression=E(kind="window", op="sum", args=[col("f", "reading")],
                    order_by=[Order(expression=col("f", "id"))]))]),
            Node(id="o", kind="sort", inputs=["w"], order_by=[Order(expression=col("w", "id"), descending=True)], limit=2)],
            [("id", "integer"), ("running", "number")])
    assert execute_sql(make("sql"), connector)["rows"] == [{"id": 4, "running": 16}, {"id": 3, "running": 6}]
    assert execute_frame(make("excel"))["rows"] == [{"id": 4, "running": 16}, {"id": 3, "running": 6}]


def test_model_alternative_backtracking_is_bounded(connector):
    bad = grouped()
    bad.nodes[-1].expressions[1].expression.args[0].name = "absent"
    good = grouped()
    for p in (bad, good):
        p.requirements[0].evidence = "analysis"
    class Provider:
        calls = 0
        def generate_analysis(self, *args):
            self.calls += 1
            return associated_model_json(bad if self.calls == 1 else good, args[1])
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("analysis", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["reasoning_model_calls"] == 2 and metrics["tot_branches"] == 1


def test_malformed_model_output_consumes_bounded_calls():
    class Provider:
        calls = 0
        def generate_analysis(self, *args):
            self.calls += 1
            return "{}"
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("analysis", sql_schema(), {}, {})
    assert metrics["reasoning_model_calls"] == 3
    assert result["verification"]["status"] == "UNRESOLVED"


def test_unresolved_is_terminal_and_legacy_resumption_remains_scoped(connector):
    from agent.reasoning.analytical_ir import Definition
    ambiguous = grouped()
    ambiguous.definitions = [Definition(id="metric", text="Which metric definition should I use?", evidence="", origin="unresolved")]
    class Provider:
        calls = 0
        def generate_analysis(self, system, user, response_schema):
            self.calls += 1
            payload = json.loads(user)
            p = copy.deepcopy(ambiguous if self.calls == 1 else grouped())
            p.requirements[0].evidence = payload["question"]
            if self.calls > 1:
                assert "previous_plan" in payload
            return associated_model_json(p, user)
    provider = Provider()
    engine = ReasoningEngine(provider)
    _, first, _ = engine.run("analysis", sql_schema(), {"synth": connector}, {}, scope="chat-1")
    assert first["verification"]["status"] == "UNRESOLVED"
    assert first["performance"]["workflow_state"] == "UNRESOLVED"
    assert not first.get("clarification") and "pending_analysis" not in first
    assert "?" not in first["answer"]
    # Explicit legacy clients can still consume their old, scoped state.
    from agent.reasoning.ambiguity_resolver import PendingAnalysis
    from agent.runtime.reasoning_cache import fingerprint
    pending = PendingAnalysis("analysis", fingerprint(sql_schema()), [], ambiguous, ["definition"], "chat-1")
    second_engine = ReasoningEngine(provider)
    _, result, metrics = second_engine.run("use the stated column sum", sql_schema(), {"synth": connector}, {}, scope="chat-1",
        resume_id=pending.id, pending_state=pending.to_dict())
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["model_calls"] == 1
    _, refused, _ = second_engine.run("answer", sql_schema(), {}, {}, scope="other-chat",
        resume_id=pending.id, pending_state=pending.to_dict())
    assert refused["verification"]["status"] == "INVALID"


def test_exploratory_policy_never_certifies_an_unsupported_business_assumption():
    from agent.reasoning.analytical_ir import Definition
    p = grouped("excel")
    p.definitions = [Definition(id="a", origin="assumption", text="Demonstration assumption", evidence="")]
    assert not verify_plan(p, excel_schema())[0].verified
    p.mode = "exploratory"
    assert not verify_plan(p, excel_schema())[0].verified
    legacy = p.model_dump(mode="json")
    legacy["mode"] = "strict"
    assert AnalyticalPlan.model_validate(legacy).mode == "exploratory"


def test_metadata_is_versioned_and_keys_are_checked(tmp_path):
    from metadata.business_metadata import BusinessMetadataStore, BusinessMetadata, apply_metadata
    store = BusinessMetadataStore(tmp_path / "metadata.db")
    data = BusinessMetadata(definitions={"metric": "A user supplied definition"})
    assert store.put(1, data)["version"] == 1
    assert store.put(1, data)["version"] == 2
    assert store.get(2)["metadata"]["definitions"] == {}
    invalid = BusinessMetadata.model_validate({"keys": [{"source": {"kind": "excel", "source_id": "Observations", "table": "Observations"}, "columns": ["bucket"]}]})
    with pytest.raises(ValueError, match="not unique"):
        apply_metadata(excel_schema(), {"version": 1, "metadata": invalid.model_dump()}, frame_sources())


def test_schema_change_is_detected_at_execution_boundary(connector):
    from execution.sql_executor import SQLExecutor, SchemaChangedError
    p = grouped()
    artifact = SQLCompiler().compile(p, sql_schema())
    changed = sql_schema()["sql"]["databases"]["synth"]
    changed["tables"]["Observations"]["columns"]["reading"]["type"] = "text"
    with pytest.raises(SchemaChangedError):
        SQLExecutor(connector).execute(artifact.query, schema=changed)


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_existing_file_connector_and_ir_execution(tmp_path, suffix):
    from connectors.excel_connector import ExcelConnector
    frame = pd.DataFrame({"arbitrary value": [2, 4, 6]})
    path = tmp_path / ("unfamiliar source." + suffix)
    if suffix == "csv":
        frame.to_csv(path, index=False)
    else:
        frame.to_excel(path, index=False, sheet_name="unfamiliar sheet")
    sources = ExcelConnector(path).load_all()
    name = next(iter(sources))
    schema = {"excel": {name: {"columns": {"arbitrary value": "int64"}}}}
    _, result, metrics = ReasoningEngine(object()).run(f"sum arbitrary value from {name}", schema, {}, sources)
    assert result["rows"] == [{"sum_arbitrary value": 12}]
    assert metrics["model_calls"] == 0


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_independent_time_branches_are_not_conjoined(connector, backend):
    def period(identifier, lower, upper):
        return Node(id=identifier, kind="filter", inputs=["s"], predicate=E(kind="binary", op="and", args=[
            E(kind="binary", op="ge", args=[col("s", "recorded"), literal(lower)]),
            E(kind="binary", op="lt", args=[col("s", "recorded"), literal(upper)])]))
    p = plan([source(backend=backend), period("prior", "2025-01-01", "2025-02-01"),
        period("current", "2025-02-01", "2025-03-01"),
        Node(id="a", kind="aggregate", inputs=["prior"], expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("prior", "reading")]))]),
        Node(id="b", kind="aggregate", inputs=["current"], expressions=[N(name="total", expression=E(kind="aggregate", op="sum", args=[col("current", "reading")]))]),
        Node(id="comparison", kind="join", inputs=["a", "b"], predicate=literal(True), expressions=[
            N(name="previous_total", expression=col("a", "total")), N(name="current_total", expression=col("b", "total"))])],
        [("previous_total", "number"), ("current_total", "number")])
    schema = sql_schema() if backend == "sql" else excel_schema()
    report, _ = verify_plan(p, schema)
    assert report.verified, [(d.constraint, d.reason) for d in report.failures]
    result = execute_sql(p, connector) if backend == "sql" else execute_frame(p)
    assert result["rows"] == [{"previous_total": 10.0, "current_total": 10.0}]


def test_aggregate_filter_is_not_the_raw_measure_interval(connector):
    p = plan([source(), Node(id="scope", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op="lt", args=[col("s", "reading"), literal(7)])),
        Node(id="total", kind="aggregate", inputs=["scope"], expressions=[N(name="value", expression=E(kind="aggregate", op="sum", args=[col("scope", "reading")]))]),
        Node(id="large", kind="filter", inputs=["total"], predicate=E(kind="binary", op="gt", args=[col("total", "value"), literal(8)]))],
        [("value", "number")])
    assert verify_plan(p, sql_schema())[0].verified
    assert execute_sql(p, connector)["rows"] == [{"value": 10.0}]


def test_contradictory_intervals_are_retained_through_sequential_alias_projections():
    p = plan([source(), Node(id="start", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op="ge", args=[col("s", "recorded"), literal("2025-02-01")])),
        Node(id="renamed", kind="project", inputs=["start"], expressions=[N(name="when", expression=col("start", "recorded"))]),
        Node(id="end", kind="filter", inputs=["renamed"],
             predicate=E(kind="binary", op="lt", args=[col("renamed", "when"), literal("2025-02-01")]))], [("when", "datetime")])
    assert any(d.constraint == "time_window" and "Contradictory" in d.reason for d in verify_plan(p, sql_schema())[0].failures)


@pytest.mark.parametrize("operator", ["gt", "lt", "ne"])
def test_impossible_self_comparison_is_rejected(operator):
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"],
        predicate=E(kind="binary", op=operator, args=[col("s", "reading"), col("s", "reading")]))],
        [("id", "integer"), ("bucket", "string"), ("reading", "number"), ("parent_id", "integer"), ("recorded", "datetime")])
    assert any("Strict self-comparison" in d.reason for d in verify_plan(p, sql_schema())[0].failures)


@pytest.mark.parametrize("contradiction", [False, True])
def test_self_join_intervals_preserve_distinct_input_rows(connector, contradiction):
    schema = sql_schema()
    reference = source().source.model_dump(mode="json")
    # Explicit test workspace relationship; every non-NULL parent_id in the
    # fixture resolves to an inspected unique observation ID.
    schema["verified_relationships"] = [{"left": {"source": reference, "columns": ["parent_id"]},
                                         "right": {"source": reference, "columns": ["id"]}}]
    p = plan([source(),
        Node(id="later", kind="filter", inputs=["s"], predicate=E(kind="binary", op="ge", args=[col("s", "recorded"), literal("2025-01-02")])),
        Node(id="earlier", kind="filter", inputs=["s"], predicate=E(kind="binary", op="lt", args=[col("s", "recorded"), literal("2025-01-02")])),
        Node(id="j", kind="join", inputs=["later", "earlier"],
             predicate=E(kind="binary", op="eq", args=[col("later", "parent_id"), col("earlier", "id")]),
             expressions=[N(name="current_date", expression=col("later", "recorded")),
                          N(name="previous_date", expression=col("earlier", "recorded"))]),
        Node(id="f", kind="filter", inputs=["j"], predicate=E(kind="binary", op="lt" if contradiction else "gt",
             args=[col("j", "current_date"), literal("2025-01-02") if contradiction else col("j", "previous_date")]))],
        [("current_date", "datetime"), ("previous_date", "datetime")])
    report, _ = verify_plan(p, schema)
    if contradiction:
        assert any(d.constraint == "time_window" and "Contradictory" in d.reason for d in report.failures)
    else:
        assert report.verified, [(d.constraint, d.reason) for d in report.failures]
        rows = execute_sql(p, connector, schema)["rows"]
        assert len(rows) == 1 and str(rows[0]["current_date"]).startswith("2025-01-03") and str(rows[0]["previous_date"]).startswith("2025-01-01")


def test_contradictory_time_windows_are_rejected():
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="and", args=[
        E(kind="binary", op="gt", args=[col("s", "recorded"), literal("2025-03-01")]),
        E(kind="binary", op="lt", args=[col("s", "recorded"), literal("2025-01-01")])])),
        Node(id="o", kind="project", inputs=["f"], expressions=[N(name="id", expression=col("f", "id"))])], [("id", "integer")])
    assert any(d.constraint == "time_window" for d in verify_plan(p, sql_schema())[0].failures)


def test_execution_failure_returns_structured_error_and_no_results(connector, monkeypatch):
    def failed(*args, **kwargs):
        raise RuntimeError("private connection information must not appear")
    monkeypatch.setattr(connector, "iter_select", failed)
    _, result, metrics = ReasoningEngine(object()).run("count rows in Observations", sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [] and result["verification"]["error_type"] == "RuntimeError"
    assert "private connection" not in json.dumps(result)
    assert metrics["sql_generation_calls"] == 0


def test_complete_grouped_grammar_and_no_partial_question_matching(connector):
    question = "Calculate the sum of reading from Observations grouped by bucket."
    _, result, metrics = ReasoningEngine(object()).run(question, sql_schema(), {"synth": connector}, {})
    assert {r["bucket"]: r["sum_reading"] for r in result["rows"]} == {"x": 10, "y": None, None: 10}
    assert metrics["model_calls"] == 0
    assert deterministic_plan(question + " Also include an undefined derived metric.", sql_schema()) is None


def test_graph_fragments_enforce_context_and_authorization():
    from agent.reasoning.graph_builder import extract_fragment
    context = dict(schema="schema-v1", authorization="owner", definitions="v1", capabilities=["cte"], time_context="absolute", configuration="v2")
    fragment = extract_fragment(grouped(), "a", **context)
    assert len(fragment.reuse(**context)) == 2
    for key in context:
        with pytest.raises(ValueError):
            fragment.reuse(**{**context, key: "changed"})


def test_cached_plan_executes_again_and_never_reuses_data_rows(connector):
    engine = ReasoningEngine(object())
    question = "count rows in Observations"
    assert engine.run(question, sql_schema(), {"synth": connector}, {})[1]["rows"] == [{"count": 4}]
    with sqlite3.connect(connector.database_name) as db:
        db.execute('INSERT INTO Observations VALUES (5,?,?,?,?)', ("z", 12, 1, "2025-03-01"))
    _, result, metrics = engine.run(question, sql_schema(), {"synth": connector}, {})
    assert result["rows"] == [{"count": 5}]
    assert metrics["cache_hits"] == 2


def test_unsupported_compilation_fallback_is_bounded_and_never_executes(connector, monkeypatch):
    from agent.compilation.dialect_registry import CapabilityError
    def unsupported(*args, **kwargs):
        raise CapabilityError("synthetic unsupported renderer", "sqlite")
    monkeypatch.setattr(SQLCompiler, "compile", unsupported)
    class Provider:
        calls = 0
        def generate_sql(self, *args):
            self.calls += 1
            return '{"sql":"SELECT 1","parameters":[]}'
    provider = Provider()
    _, result, metrics = ReasoningEngine(provider).run("count rows in Observations", sql_schema(), {"synth": connector}, {})
    assert provider.calls == 1 and metrics["sql_generation_calls"] == 1
    assert result["rows"] == [] and result["verification"]["status"] == "UNRESOLVED"


def test_explicit_model_grouping_expression_is_normalized_and_repaired(connector):
    raw = grouped().model_dump(mode="json")
    raw["nodes"][1]["group_by"] = [raw["nodes"][1]["expressions"][0]["expression"]]
    raw["nodes"][1]["expressions"] = raw["nodes"][1]["expressions"][1:]
    raw["nodes"][1]["grain"] = []
    raw["contract"]["fields"][0]["nullable"] = False
    class Provider:
        def generate_analysis(self, *args):
            return associated_model_json(raw, args[1])
    _, result, metrics = ReasoningEngine(Provider()).run("analysis", sql_schema(), {"synth": connector}, {})
    assert result["verification"]["status"] == "VERIFIED"
    assert metrics["model_calls"] == 1 and metrics["repair_attempts"] == 1
    assert metrics["wire_normalizations"] == 1


def test_project_nodes_cannot_hide_undefined_business_formulas():
    p = plan([source(), Node(id="p", kind="project", inputs=["s"], expressions=[N(name="metric",
        expression=E(kind="binary", op="mul", args=[col("s", "reading"), literal(2)]))])], [("metric", "number")])
    report, _ = verify_plan(p, sql_schema(), "analysis")
    assert any(d.constraint == "business_definition" for d in report.failures)


def test_null_replacement_cannot_be_invented():
    p = plan([source(), Node(id="p", kind="project", inputs=["s"], expressions=[N(name="metric",
        expression=E(kind="binary", op="coalesce", args=[col("s", "reading"), literal(0)]))])], [("metric", "number")])
    assert not verify_plan(p, sql_schema(), "analysis")[0].verified


@pytest.mark.parametrize("question,constraint", [("recent analysis", "time_window"), ("unusual analysis", "business_definition")])
def test_unknown_time_windows_and_anomaly_thresholds_are_exposed(question, constraint):
    p = grouped()
    p.requirements[0].evidence = question
    assert any(d.constraint == constraint for d in verify_plan(p, sql_schema(), question)[0].failures)


@pytest.mark.parametrize("operation,unit,expected", [
    ("date_part", "year", [2025, 2025, 2025, 2025]),
    ("date_add", "day", ["2025-01-02", "2025-01-04", "2025-02-02", "2025-02-03"])])
def test_date_operation_result_parity(operation, unit, expected, connector):
    for backend in ("sql", "excel"):
        expression = E(kind="date", op=operation, unit=unit, args=[col("s", "recorded")] + ([literal(1)] if operation == "date_add" else []))
        p = plan([source(backend=backend), Node(id="p", kind="project", inputs=["s"], expressions=[N(name="value", expression=expression)])],
                 [("value", "integer" if operation == "date_part" else "datetime")])
        result = execute_sql(p, connector) if backend == "sql" else execute_frame(p)
        values = [r["value"] for r in result["rows"]]
        if operation == "date_add":
            values = [v[:10] for v in values]
        assert values == expected


def test_native_sqlite_query_budget_interrupts_and_cleans_up(connector):
    from agent.runtime.execution_budget import active_budget
    from security.sql_validator import validate_select
    query = "SELECT COUNT(*) AS rows_count FROM " + " CROSS JOIN ".join(f'"Observations" AS a{i}' for i in range(16))
    query = validate_select(query, schema=sql_schema()["sql"]["databases"]["synth"], dialect="sqlite", parameter_style="named")
    context = active_budget.set(ExecutionBudget(timeout_seconds=0.02))
    try:
        with pytest.raises(BudgetExceeded):
            connector.execute_select(query)
    finally:
        active_budget.reset(context)
    assert connector.execute_select('SELECT COUNT(*) AS n FROM "Observations"')["rows"] == [{"n": 4}]


def test_nonnegative_count_invariant():
    p = deterministic_plan("count rows in Observations", sql_schema())
    with pytest.raises(ResultVerificationError, match="nonnegative"):
        verify_result(p, {"rows": [{"count": -1}], "row_count": 1})


def test_identical_graph_sources_are_reused_but_join_aliases_remain_distinct():
    from agent.reasoning.graph_builder import merge_identical_nodes
    p = grouped()
    second = source("second")
    other = copy.deepcopy(p.nodes[1]); other.id = "b"; other.inputs = ["second"]
    for output in other.expressions:
        for e in output.expression.walk():
            if e.kind == "column":
                e.ref = "second"
    other.expressions[1].expression.op = "max"
    join = Node(id="j", kind="join", inputs=["a", "b"], requirements=["r"],
                predicate=E(kind="binary", op="eq", args=[col("a", "bucket"), col("b", "bucket")]),
                expressions=[N(name="bucket", expression=col("a", "bucket")), N(name="total", expression=col("a", "total")), N(name="records", expression=col("b", "records"))])
    p.nodes = p.nodes + [second, other, join]; p.output = "j"
    merged = merge_identical_nodes(p)
    assert sum(n.kind == "source" for n in merged.nodes) == 1
    assert verify_plan(merged, sql_schema())[0].verified
    self_join = plan([source(), source("second"), Node(id="j", kind="join", inputs=["s", "second"],
        predicate=E(kind="binary", op="eq", args=[col("s", "id"), col("second", "id")]),
        expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    assert sum(n.kind == "source" for n in merge_identical_nodes(self_join).nodes) == 2


def test_many_to_one_join_does_not_falsely_reject_detail_counts(connector):
    p = join_plan()
    p.nodes.append(Node(id="a", kind="aggregate", inputs=["j"], requirements=["r"],
                        expressions=[N(name="n", expression=E(kind="aggregate", op="count"))]))
    p.output = "a"
    p.contract = OutputContract(fields=[OutputField(name="n", dtype="integer", requirements=["r"])])
    assert execute_sql(p, connector)["rows"] == [{"n": 3}]


def test_aggregate_ordering_is_preserved_across_backends(connector):
    for backend in ("sql", "excel"):
        p = grouped(backend)
        p.nodes[-1].order_by = [Order(expression=copy.deepcopy(p.nodes[-1].expressions[1].expression), descending=True)]
        result = execute_sql(p, connector) if backend == "sql" else execute_frame(p)
        assert [r["total"] for r in result["rows"]] == [10, 10, None]


def test_explicit_csv_date_parsing_and_invalid_values_are_disclosed():
    schema = {"excel": {"TextFrame": {"columns": {"stamp": "object"}}}}
    p = plan([source("s", "TextFrame", "excel"), Node(id="p", kind="project", inputs=["s"], expressions=[N(name="date",
        expression=E(kind="date", op="date_parse", args=[col("s", "stamp"), literal("YYYY-MM-DD")]))])], [("date", "date")])
    question = "analysis with YYYY-MM-DD"
    p.requirements[0].evidence = question
    assert not verify_plan(p, schema, "analysis")[0].verified
    artifact = DataFrameCompiler().compile(p, schema, question=question)
    result = DataFrameCompiler().execute(artifact, {"TextFrame": pd.DataFrame({"stamp": ["2025-02-01", "2025-02-30", None]})}, schema, question=question)
    result = verify_result(p, result)
    assert result["rows"][0]["date"].startswith("2025-02-01")
    assert [r["date"] for r in result["rows"]][1:] == [None, None]
    assert "Unparseable" in result["limitations"][0]


def test_model_cannot_attach_fabricated_definition_to_an_unrelated_user_quote():
    from agent.reasoning.analytical_ir import Definition
    p = grouped()
    p.definitions = [Definition(id="invented", origin="question", text="Invented business formula", evidence="analysis")]
    assert any(d.constraint == "business_definition" for d in verify_plan(p, sql_schema(), "analysis")[0].failures)


def test_dataframe_type_changes_cannot_turn_numeric_sum_into_string_concatenation():
    p = grouped("excel")
    schema = excel_schema()
    sources = frame_sources()
    sources["Observations"]["reading"] = sources["Observations"]["reading"].astype(str)
    artifact = DataFrameCompiler().compile(p, schema)
    with pytest.raises(ValueError, match="types changed"):
        DataFrameCompiler().execute(artifact, sources, schema)
