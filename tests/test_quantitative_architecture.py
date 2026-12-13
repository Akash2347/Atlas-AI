"""Varied names/values exercise shared construction, semantics and repair."""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from test_atlas_v2 import connector
from test_output_contract_coverage import case, extract

from agent.reasoning.tot_controller import ToTController
from agent.runtime.execution_budget import ExecutionBudget
from agent.verification.plan_verifier import verify_plan


@pytest.mark.parametrize("label", ["Unit_Code", "Service Area", "asset_number"])
def test_declared_group_alias_materializes_only_unique_physical_identity(label):
    wire, schema, _, question = case(label=label)
    alias = label.replace("_", " ").lower()
    wire["nodes"][0]["group_by"] = [alias]
    wire["contract"]["fields"][0]["name"] = alias
    p = extract(wire, schema, question)
    assert verify_plan(p, schema, question)[0].verified
    group = next(e for n in p.nodes if n.id == "n1" for e in n.expressions if e.name == alias)
    assert group.expression.name == label


def test_repair_proposal_cannot_mutate_parent_and_rejects_new_violation():
    wire, schema, _, question = case()
    p = extract(wire, schema, question)
    # Existing explicit sort is wrong, but correcting it must not invent a filter.
    p.nodes[2].order_by[0].descending = False
    original = p.canonical()
    budget = ExecutionBudget(max_repairs=2)
    def alternative(parent, failures):
        parent.nodes[2].order_by[0].descending = True
        parent.nodes[1].expressions[0].expression.args[0].name = "absent_measure"
        return parent
    result = ToTController().search(p, schema, budget, question=question, alternative=alternative)
    assert p.canonical() == original
    assert not result.report.verified
    assert any(c.get("failure_reason") == "NEW_VERIFICATION_FAILURE" for c in result.candidates)
    assert budget.repair_metrics["model_assisted_repair_attempts"] >= 1


def test_model_repair_is_counted_even_when_it_repeats_the_same_plan():
    wire, schema, _, question = case(False)
    p = extract(wire, schema, question)
    budget = ExecutionBudget(max_repairs=1)
    result = ToTController().search(p, schema, budget, question=question, alternative=lambda parent, failures: deepcopy(parent))
    assert not result.report.verified and result.repairs >= 1
    assert budget.repair_metrics["model_assisted_repair_attempts"] == 1
    assert budget.repair_metrics["rejected_repairs"] >= 1


def test_compact_predicate_schema_does_not_accept_bare_numeric_or_column_arrays():
    from agent.reasoning.planning_wire import proposal_schema
    schema = proposal_schema()
    branches = [n for n in schema["$defs"]["Node"]["oneOf"] if n["properties"]["kind"]["enum"] in [["filter"], ["join"]]]
    assert branches and all(n["properties"]["predicate"] == {"$ref": "#/$defs/CompactPredicate"} for n in branches)
    pred = schema["$defs"]["CompactPredicate"]["anyOf"]
    assert not any(n.get("type") == "number" for n in pred)
    assert not any(n.get("type") == "array" and n["prefixItems"][0].get("pattern") for n in pred)


@pytest.mark.parametrize("value", [3, 17, 203, 1007])
def test_numeric_roles_are_composed_without_turning_thresholds_into_limits(value):
    from agent.reasoning.quantitative_semantics import quantitative_context
    evidence = quantitative_context(f"Find the top {value} units with Amount more than {value * 7} rounded to 2 decimal places")
    assert [(f["role"], Decimal(f["value"])) for f in evidence["quantities"]] == [
        ("limit", Decimal(value)), ("threshold", Decimal(value * 7)), ("precision", Decimal(2))]


@pytest.mark.parametrize("text,role,value", [
    ("Employee ID 00300", "identifier", "00300"), ("Invoice number 202401", "identifier", "202401"),
    ("Product model 15", "identifier", "15"), ("rate above 12.5%", "percentage", "0.125"),
    ("top 10% of units", "percentile", "0.1"), ("skip 25 results", "offset", "25"),
    ("every 10th record", "ordinal", "10"), ("duration 2 hours", "duration", "2"),
])
def test_quantitative_roles_preserve_units_and_identifier_lexemes(text, role, value):
    from agent.reasoning.quantitative_semantics import quantitative_context
    values = quantitative_context(text)["quantities"]
    assert len(values) == 1 and values[0]["role"] == role and values[0]["normalized_value"] == value


@pytest.mark.parametrize("number", ["1,234.5", "-2.875e3", "+4.2E-4", "98765432109876543210"])
def test_comparison_grammar_uses_exact_decimal_normalization(number):
    from agent.verification.question_constraints import _numeric_facts, _token
    values = list(_numeric_facts("Find readings greater than " + number))
    assert len(values) == 1 and values[0][2] == _token(Decimal(number.replace(",", "")))


@pytest.mark.parametrize("year", [1996, 2000, 2024, 2032])
def test_absolute_year_and_month_ranges_preserve_leap_calendar(year):
    from agent.reasoning.quantitative_semantics import temporal_facts
    ref = datetime(year, 3, 31, 12, tzinfo=timezone.utc)
    month = temporal_facts(f"Revenue during February {year}", reference=ref)[0]
    assert month.start == f"{year}-02-01" and month.end == f"{year}-03-01"
    rolling = temporal_facts("Revenue over the last 1 months", reference=ref)[0]
    assert rolling.start.startswith(f"{year}-02-29")
    single = temporal_facts(f"Revenue in {year}", reference=ref)[0]
    assert single.start == f"{year}-01-01" and single.end == f"{year+1}-01-01"


def test_calendar_month_rolling_window_and_elapsed_hours_are_distinct_across_dst():
    from agent.reasoning.quantitative_semantics import temporal_facts
    ref = datetime(2032, 3, 15, 12, tzinfo=ZoneInfo("America/New_York"))
    prior = temporal_facts("previous month", reference=ref)[0]
    rolling = temporal_facts("last 1 months", reference=ref)[0]
    hours = temporal_facts("last 24 hours", reference=datetime(2032, 3, 14, 12, tzinfo=ref.tzinfo))[0]
    assert (prior.start, prior.end) == ("2032-02-01", "2032-03-01")
    assert rolling.start.startswith("2032-02-15T12:00")
    assert datetime.fromisoformat(hours.end).astimezone(timezone.utc) - datetime.fromisoformat(hours.start).astimezone(timezone.utc) == __import__('datetime').timedelta(hours=24)


def test_relative_reference_timestamp_is_owned_by_request_not_repair_wall_clock():
    from agent.reasoning.quantitative_semantics import request_now, quantitative_context
    from agent.runtime.execution_budget import active_budget
    ref = datetime(2031, 12, 31, 23, 59, tzinfo=timezone.utc)
    budget = ExecutionBudget(reference_timestamp=ref)
    token = active_budget.set(budget)
    try:
        assert request_now() == ref
        assert quantitative_context("previous year") == quantitative_context("previous year")
        assert quantitative_context("previous year")["temporal"][0]["start"] == "2030-01-01"
    finally: active_budget.reset(token)


def test_percentage_selection_does_not_become_a_fixed_row_limit():
    from agent.reasoning.question_operations import selection_facts
    assert selection_facts("Find top 12% of units") == []


def test_date_ranges_are_half_open_and_clock_times_are_not_durations():
    from agent.reasoning.quantitative_semantics import temporal_facts
    fact = temporal_facts("Events between 2032-02-28 and 2032-02-29")[0]
    assert (fact.start, fact.end, fact.upper_inclusive) == ("2032-02-28", "2032-03-01", False)
    clock = temporal_facts("Events after 6:15 PM")[0]
    assert clock.kind == "clock_time" and clock.start == "18:15:00"


@pytest.mark.parametrize("year", [1987, 2001, 2036])
def test_absolute_temporal_scope_is_checked_against_boundaries_not_just_any_date_filter(year):
    from test_atlas_v2 import source, plan, sql_schema
    from agent.reasoning.analytical_ir import Node, Expression as E, col, literal
    question = f"Show records from Observations in {year}"
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="and", args=[
        E(kind="binary", op="ge", args=[col("s", "recorded"), literal(f"{year}-01-01")]),
        E(kind="binary", op="lt", args=[col("s", "recorded"), literal(f"{year+1}-01-01")])]))], [(name, dtype) for name, dtype in [("id", "integer"), ("bucket", "string"), ("reading", "number"), ("parent_id", "integer"), ("recorded", "datetime")]])
    assert verify_plan(p, sql_schema(), question)[0].verified
    p.nodes[-1].predicate.args[1].args[1].value = f"{year+2}-01-01"
    assert any(d.constraint == "time_window" for d in verify_plan(p, sql_schema(), question)[0].failures)


def test_calendar_scope_under_or_is_not_a_guaranteed_requirement():
    from test_atlas_v2 import source, plan, sql_schema
    from agent.reasoning.analytical_ir import Node, Expression as E, NamedExpression as N, col, literal
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="or", args=[
        E(kind="binary", op="eq", args=[E(kind="date", op="date_part", unit="year", args=[col("s", "recorded")]), literal(2036)]),
        E(kind="binary", op="gt", args=[col("s", "reading"), literal(0)])]), expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    assert any(d.constraint == "time_window" for d in verify_plan(p, sql_schema(), "Show records in 2036")[0].failures)


def test_fiscal_year_requires_metadata_and_honors_explicit_year_labelling():
    from agent.reasoning.quantitative_semantics import quantitative_context
    question = "Revenue in fiscal year 2033"
    assert quantitative_context(question)["temporal"][0]["issue"]
    facts = quantitative_context(question, {"temporal_metadata": {"fiscal_year_start_month": 4, "fiscal_year_label": "end"}})["temporal"]
    assert (facts[0]["start"], facts[0]["end"], facts[0]["issue"]) == ("2032-04-01", "2033-04-01", None)


def test_typed_literals_reject_nonfinite_numbers_and_invalid_dates():
    from agent.reasoning.analytical_ir import Expression as E
    from pydantic import ValidationError
    for value in [float("inf"), float("nan")]:
        with pytest.raises(ValidationError): E(kind="literal", value=value)
    with pytest.raises(ValidationError): E(kind="literal", literal_type="date", value="2031-02-29")
    assert E(kind="literal", literal_type="string", value="00300").value == "00300"


def temporal_frame_plan():
    import pandas as pd
    from metadata.schema_inspector import inspect_dataframe
    from agent.reasoning.analytical_ir import Node, Expression as E, NamedExpression as N, col
    from test_atlas_v2 import source, plan
    frame = pd.DataFrame({"id": [1, 2, 3], "started": pd.to_datetime(["2032-03-01 15:30", "2032-03-01 16:15", "2032-03-01 18:00"]),
        "finished": pd.to_datetime(["2032-03-01 18:30", "2032-03-01 18:15", "2032-03-01 18:30"])})
    schema = {"excel": {"Observations": inspect_dataframe(frame, "Observations")}, "sql": {"databases": {}}}
    p = plan([source(backend="excel"), Node(id="d", kind="derive", inputs=["s"], expressions=[N(name="id", expression=col("s", "id")),
        N(name="duration", expression=E(kind="date", op="elapsed_seconds", args=[col("s", "finished"), col("s", "started")]))]),
        Node(id="f", kind="filter", inputs=["d"], predicate=E(kind="binary", op="gt", args=[col("d", "duration"), E(kind="literal", value=2, unit="hour")]))],
        [("id", "integer"), ("duration", "number")])
    return p, schema, {"Observations": frame}


def test_elapsed_duration_comparison_converts_hours_to_seconds_without_changing_clock_time():
    from agent.compilation.excel_compiler import DataFrameCompiler
    p, schema, frames = temporal_frame_plan()
    question = "Find entries lasting more than 2 hours"
    report, ctx = verify_plan(p, schema, question)
    assert report.verified
    assert ctx.shapes["d"].fields["duration"].unit == "second"
    compiler = DataFrameCompiler()
    result = compiler.execute(compiler.compile(p, schema, question=question), frames, schema, question=question)
    assert result["rows"] == [{"id": 1, "duration": 10800.0}]


@pytest.mark.parametrize("dialect", ["mssql", "mysql", "postgresql"])
def test_typed_duration_and_time_compilation_preserves_dialect_and_units(dialect):
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    p, schema, _ = temporal_frame_plan()
    metadata = schema["excel"]["Observations"]
    schema = {"excel": {}, "sql": {"databases": {"synth": {"dialect": dialect, "server_version": "16.0", "tables": {"Observations": metadata}, "relationships": []}}}}
    p.nodes[0].source.kind, p.nodes[0].source.source_id = "sql", "synth"
    artifact = SQLCompiler().compile(p, schema)
    verify_sql_artifact(artifact, p, schema)
    assert "3600" in artifact.query.sql


def test_clock_time_uses_complete_time_value_and_rejects_hour_only_substitution():
    from agent.reasoning.analytical_ir import Expression as E, Node, NamedExpression as N, col
    from agent.compilation.excel_compiler import DataFrameCompiler
    p, schema, frames = temporal_frame_plan()
    p.nodes = [p.nodes[0], Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="gt", args=[
        E(kind="date", op="time_of_day", args=[col("s", "finished")]), E(kind="literal", literal_type="time", value="18:15:00")]),
        expressions=[N(name="id", expression=col("s", "id"))])]
    p.output = "f"
    p.contract.fields = p.contract.fields[:1]
    question = "Find entries finished after 6:15 PM"
    assert verify_plan(p, schema, question)[0].verified
    compiler = DataFrameCompiler()
    assert compiler.execute(compiler.compile(p, schema, question=question), frames, schema, question=question)["rows"] == [{"id": 1}, {"id": 3}]
    p.nodes[-1].predicate.args[0] = E(kind="date", op="date_part", unit="hour", args=[col("s", "finished")])
    p.nodes[-1].predicate.args[1] = E(kind="literal", value=18)
    assert not verify_plan(p, schema, question)[0].verified


@pytest.mark.parametrize("backend", ["sql", "excel"])
def test_portable_rounding_and_integer_remainder_have_independent_values(backend, connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from test_atlas_v2 import source, plan, sql_schema, excel_schema, frame_sources
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.compilation.excel_compiler import DataFrameCompiler
    p = plan([source(backend=backend), Node(id="p", kind="project", inputs=["s"], expressions=[
        N(name="rounded", expression=E(kind="binary", op="round", args=[col("s", "reading"), literal(2)])),
        N(name="remainder", expression=E(kind="binary", op="mod", args=[col("s", "id"), literal(3)]))])], [("rounded", "number"), ("remainder", "integer")])
    schema = sql_schema() if backend == "sql" else excel_schema()
    if backend == "sql":
        artifact = SQLCompiler().compile(p, schema)
        result = connector.execute_select(artifact.query.sql, artifact.query.parameters)
    else:
        compiler = DataFrameCompiler()
        result = compiler.execute(compiler.compile(p, schema), frame_sources(), schema)
    assert result["rows"] == [{"rounded": 4., "remainder": 1}, {"rounded": 6., "remainder": 2}, {"rounded": None, "remainder": 0}, {"rounded": 10., "remainder": 1}]


@pytest.mark.parametrize("operator,expected", [("median", 6.), ("var_samp", 28 / 3), ("var_pop", 56 / 9),
    ("stddev_samp", (28 / 3) ** .5), ("stddev_pop", (56 / 9) ** .5), ("corr", 1.)])
def test_statistics_have_explicit_variant_and_native_dataframe_results(operator, expected):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan, excel_schema, frame_sources
    from agent.compilation.excel_compiler import DataFrameCompiler
    args = [col("s", "reading")] + ([col("s", "id")] if operator == "corr" else [])
    p = plan([source(backend="excel"), Node(id="a", kind="aggregate", inputs=["s"], expressions=[N(name="value", expression=E(kind="aggregate", op=operator, args=args))])], [("value", "number")])
    schema, compiler = excel_schema(), DataFrameCompiler()
    result = compiler.execute(compiler.compile(p, schema), frame_sources(), schema)
    assert result["rows"][0]["value"] == pytest.approx(expected)


@pytest.mark.parametrize("dialect,operator,allowed", [("sqlite", "median", False), ("mssql", "median", False), ("mssql", "var_pop", True),
    ("mysql", "stddev_samp", True), ("postgresql", "median", True), ("postgresql", "corr", True)])
def test_statistical_capabilities_do_not_guess_backend_support(dialect, operator, allowed):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan, sql_schema
    from agent.compilation.sql_compiler import SQLCompiler
    args = [col("s", "reading")] + ([col("s", "id")] if operator == "corr" else [])
    p = plan([source(), Node(id="a", kind="aggregate", inputs=["s"], expressions=[N(name="value", expression=E(kind="aggregate", op=operator, args=args))])], [("value", "number")])
    schema = sql_schema(dialect)
    assert verify_plan(p, schema)[0].verified == allowed
    if allowed:
        from agent.verification.compiled_query_verifier import verify_sql_artifact
        verify_sql_artifact(SQLCompiler().compile(p, schema), p, schema)


def test_numeric_range_cannot_be_split_across_unrelated_columns():
    from test_atlas_v2 import source, plan, sql_schema
    from agent.reasoning.analytical_ir import Node, Expression as E, NamedExpression as N, col, literal
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="and", args=[
        E(kind="binary", op="ge", args=[col("s", "reading"), literal(2)]),
        E(kind="binary", op="le", args=[col("s", "id"), literal(17)])]), expressions=[N(name="reading", expression=col("s", "reading"))])], [("reading", "number")])
    assert any("same verified value" in d.reason for d in verify_plan(p, sql_schema(), "Find reading between 2 and 17")[0].failures)


def test_four_digit_threshold_ranges_are_not_assumed_to_be_calendar_years():
    from agent.reasoning.quantitative_semantics import quantitative_context
    context = quantitative_context("Find readings between 2023 and 2025")
    assert context["temporal"] == []
    assert [(f["role"], f["operator"]) for f in context["quantities"]] == [("threshold", "ge"), ("threshold", "le")]


def test_invalid_user_calendar_literals_remain_explicit_unresolved_input():
    from agent.reasoning.quantitative_semantics import temporal_facts
    assert temporal_facts("on 2031-02-29")[0].issue


def test_internal_boolean_failure_is_actionable_and_never_user_ambiguity():
    from test_atlas_v2 import source, plan, sql_schema
    from agent.reasoning.analytical_ir import Node, col
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=col("s", "reading"))],
        [("id", "integer"), ("bucket", "string"), ("reading", "number"), ("parent_id", "integer"), ("recorded", "datetime")])
    diagnostic = next(d for d in verify_plan(p, sql_schema())[0].failures if d.reason == "Predicate must be boolean")
    assert diagnostic.category == "IR_VALIDATION_FAILURE" and diagnostic.expected == "boolean predicate"
    assert diagnostic.observed["dtype"] == "number" and diagnostic.expression == "predicate"
    assert diagnostic.deterministic_repair_possible is False


@pytest.mark.parametrize("word,begin,end", [("yesterday", "2032-02-28", "2032-02-29"),
    ("today", "2032-02-29", "2032-03-01"), ("tomorrow", "2032-03-01", "2032-03-02")])
def test_relative_days_use_one_calendar_and_cache_reference(word, begin, end):
    from agent.reasoning.quantitative_semantics import temporal_facts
    fact = temporal_facts(word, reference=datetime(2032, 2, 29, 9, tzinfo=timezone.utc))[0]
    assert (fact.start, fact.end, fact.relative) == (begin, end, True)


def test_year_to_date_preserves_reference_instant_and_calendar_start():
    from agent.reasoning.quantitative_semantics import temporal_facts
    ref = datetime(2032, 2, 29, 9, 14, tzinfo=ZoneInfo("Asia/Kolkata"))
    fact = temporal_facts("year-to-date", reference=ref)[0]
    assert fact.start == "2032-01-01T00:00:00+05:30" and fact.end == ref.isoformat()
    assert fact.relative and not fact.upper_inclusive


@pytest.mark.parametrize("scale,multiplier", [("percent", 100), ("ratio", 1)])
def test_percentage_execution_uses_verified_source_scale(scale, multiplier):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col
    from test_atlas_v2 import source, plan, excel_schema, frame_sources
    from agent.compilation.excel_compiler import DataFrameCompiler
    schema, frames = excel_schema(), frame_sources()
    frames["Observations"]["reading"] = frames["Observations"]["reading"] / 100 * multiplier
    schema["excel"]["Observations"]["columns"]["reading"]["unit"] = scale
    p = plan([source(backend="excel"), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op="gt", args=[
        col("s", "reading"), E(kind="literal", value=.05, unit="ratio")]), expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    question = "Find readings above 5%"
    report, _ = verify_plan(p, schema, question)
    assert report.verified, report.model_dump()
    compiler = DataFrameCompiler()
    assert compiler.execute(compiler.compile(p, schema, question=question), frames, schema, question=question)["rows"] == [{"id": 2}, {"id": 4}]
    del schema["excel"]["Observations"]["columns"]["reading"]["unit"]
    assert any("metric scale" in d.reason for d in verify_plan(p, schema, question)[0].failures)


@pytest.mark.parametrize("divisor", [3, 7, 19])
def test_periodic_selection_requires_actual_row_positions(divisor):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col, literal
    from test_atlas_v2 import source, plan, sql_schema
    p = plan([source(), Node(id="d", kind="derive", inputs=["s"], expressions=[N(name="id", expression=col("s", "id")),
        N(name="position", expression=E(kind="window", op="row_number", order_by=[Order(expression=col("s", "id"))]))]),
        Node(id="f", kind="filter", inputs=["d"], predicate=E(kind="binary", op="eq", args=[
            E(kind="binary", op="mod", args=[col("d", "position"), literal(divisor)]), literal(0)]),
            expressions=[N(name="id", expression=col("d", "id"))])], [("id", "integer")])
    question = f"Show every {divisor}th record ordered by id"
    assert verify_plan(p, sql_schema(), question)[0].verified
    p.nodes[-1].predicate.args[0].args[0] = col("d", "id")
    assert any("row position" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)


def test_date_after_literal_excludes_the_entire_calendar_day():
    from agent.reasoning.quantitative_semantics import temporal_facts, temporal_bounds
    fact = temporal_facts("Show entries after 2032-02-28")[0]
    assert temporal_bounds(asdict(fact), "date")["start"] == "2032-02-29"


def test_sqlite_typed_date_literal_keeps_full_date(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E
    from test_atlas_v2 import source, plan, sql_schema
    from agent.compilation.sql_compiler import SQLCompiler
    p = plan([source(), Node(id="p", kind="project", inputs=["s"], expressions=[
        N(name="day", expression=E(kind="literal", literal_type="date", value="2032-02-29"))])], [("day", "date")])
    artifact = SQLCompiler().compile(p, sql_schema())
    result = connector.execute_select(artifact.query.sql, artifact.query.parameters)
    assert result["rows"] == [{"day": "2032-02-29"}] * 4


def test_subday_date_addition_establishes_timestamp_precision(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from test_atlas_v2 import source, plan, sql_schema
    from agent.compilation.sql_compiler import SQLCompiler
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["recorded"]["type"] = "date"
    p = plan([source(), Node(id="p", kind="project", inputs=["s"], expressions=[N(name="offset_time", expression=E(
        kind="date", op="date_add", unit="second", args=[col("s", "recorded"), literal(37)]))])], [("offset_time", "datetime")])
    report, context = verify_plan(p, schema)
    assert report.verified and context.shapes["p"].fields["offset_time"].dtype == "datetime"
    artifact = SQLCompiler().compile(p, schema)
    assert connector.execute_select(artifact.query.sql, artifact.query.parameters)["rows"][0]["offset_time"] == "2025-01-01 00:00:37"


@pytest.mark.parametrize("dtype,operator,boundary", [("date", "gt", "2032-02-28"), ("date", "ge", "2032-02-29"), ("datetime", "gt", "2032-02-28")])
def test_strict_date_comparisons_respect_source_precision(dtype, operator, boundary):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, col, literal
    from test_atlas_v2 import source, plan, sql_schema
    schema = sql_schema()
    schema["sql"]["databases"]["synth"]["tables"]["Observations"]["columns"]["recorded"]["type"] = dtype
    p = plan([source(), Node(id="f", kind="filter", inputs=["s"], predicate=E(kind="binary", op=operator,
        args=[col("s", "recorded"), literal(boundary)]), expressions=[N(name="id", expression=col("s", "id"))])], [("id", "integer")])
    assert verify_plan(p, schema, "Show records where recorded is after 2032-02-28")[0].verified


def test_population_percentage_proves_complete_count_and_actual_selection(connector):
    from agent.reasoning.analytical_ir import Node, NamedExpression as N, Expression as E, Order, col
    from test_atlas_v2 import source, plan, sql_schema
    from agent.compilation.sql_compiler import SQLCompiler
    p = plan([source(), Node(id="w", kind="derive", inputs=["s"], expressions=[N(name="id", expression=col("s", "id")),
        N(name="position", expression=E(kind="window", op="row_number", order_by=[Order(expression=col("s", "id"), descending=True)])),
        N(name="population", expression=E(kind="window", op="count", frame_end=None))]),
        Node(id="f", kind="filter", inputs=["w"], predicate=E(kind="binary", op="le", args=[
            E(kind="binary", op="div", args=[col("w", "position"), col("w", "population")]), E(kind="literal", value=.5, unit="ratio")]),
            expressions=[N(name="id", expression=col("w", "id"))])], [("id", "integer")])
    question = "Find the top 50% of records by id"
    report, _ = verify_plan(p, sql_schema(), question)
    assert report.verified, report.model_dump()
    artifact = SQLCompiler().compile(p, sql_schema(), question=question)
    assert {r["id"] for r in connector.execute_select(artifact.query.sql, artifact.query.parameters)["rows"]} == {3, 4}
    p.nodes[1].expressions[-1].expression.frame_end = 0
    assert any("complete same-population" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
    p.nodes[1].expressions[-1].expression.frame_end = None
    p.nodes[-1].predicate.op = "or"
    p.nodes[-1].predicate.args = [E(kind="binary", op="le", args=[E(kind="binary", op="div", args=[col("w", "position"), col("w", "population")]), E(kind="literal", value=.5, unit="ratio")]), E(kind="literal", value=True)]
    assert any("complete same-population" in d.reason for d in verify_plan(p, sql_schema(), question)[0].failures)
