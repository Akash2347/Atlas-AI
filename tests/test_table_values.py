"""Actual source values survive compact planning, execution and serialization."""
import copy
import datetime
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import sqlite3
import subprocess

import pandas as pd
import pytest

from agent.compilation.excel_compiler import DataFrameCompiler
from agent.compilation.sql_compiler import SQLCompiler
from agent.reasoning.engine import ReasoningEngine
from agent.reasoning.planning_wire import CompactPlanError, expand_expression, VERSION
from agent.reasoning.requirements import RequirementExtractor
from agent.verification.compiled_query_verifier import (
    verify_dataframe_artifact,
    verify_sql_artifact,
)
from agent.verification.plan_verifier import verify_plan
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor
from metadata.schema_inspector import inspect_dataframe


@pytest.fixture(params=["sql", "excel"])
def values_source(request, tmp_path, monkeypatch):
    frame = pd.DataFrame({"code": ["TX-A", "TX-B", "TX-C"], "units": [3, 2, 1],
                          "price": [450.5, 300.0, None],
                          "day": [datetime.date(2025, 1, 2), None, datetime.date(2025, 1, 4)]})
    connector = None
    if request.param == "sql":
        path = tmp_path / "values.db"
        with sqlite3.connect(path) as db:
            frame.to_sql("Entries", db, index=False)
        monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
        connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="values")
        schema = {"sql": {"databases": {"values": connector.get_schema_metadata()}}, "excel": {}}
    else:
        buffer = io.BytesIO()
        frame.to_excel(buffer, index=False)
        buffer.seek(0)
        frame = pd.read_excel(buffer)
        schema = {"sql": {"databases": {}}, "excel": {"Entries": inspect_dataframe(frame, "Entries")}}
    yield request.param, schema, connector, {"Entries": frame}
    if connector:
        connector.close()


def proposal(operation="rows", *, corrupt=False):
    names = ["code", "units", "price", "day"]
    nodes = []
    parent = "s0"
    if operation == "filter":
        nodes.append({"id": "n1", "kind": "filter", "inputs": [parent],
                      "predicate": ["gt", [parent, "units"], 1], "requirements": ["req_1"]})
        parent = "n1"
    if operation == "aggregate":
        names = ["total"]
        nodes.append({"id": "n2", "kind": "aggregate", "inputs": [parent], "group_by": [],
                      "expressions": {"total": ["sum", [parent, "units"]]}, "requirements": ["req_1"]})
    else:
        nodes.append({"id": "n2", "kind": "output", "inputs": [parent],
                      "expressions": {name: name if corrupt else [parent, name] for name in names},
                      "requirements": ["req_1"]})
        nodes.append({"id": "n3", "kind": "sort", "inputs": ["n2"],
                      "order_by": [{"expression": ["n2", "units"], "descending": True}],
                      "requirements": ["req_1"]})
    return {"wire_version": VERSION,
            "requirements": [{"id": "req_1", "kind": "output", "text": "analysis", "source_clause_ids": [0]}],
            "nodes": nodes, "output": nodes[-1]["id"],
            "contract": {"fields": [{"name": name, "requirements": ["req_1"]} for name in names]}}


class Proposals:
    compact_planning = True
    def __init__(self, *payloads):
        self.payloads = payloads
        self.calls = 0
    def generate_analysis(self, system, request, grammar):
        payload = copy.deepcopy(self.payloads[min(self.calls, len(self.payloads) - 1)])
        self.calls += 1
        return json.dumps(payload)


@pytest.mark.parametrize("value", ["code", "units", "day", "unknown", ""])
def test_ambiguous_string_expressions_are_rejected(value):
    with pytest.raises(CompactPlanError, match="Bare string"):
        expand_expression(value)
    assert expand_expression({"kind": "literal", "value": value}) == {"kind": "literal", "value": value}


def test_nested_string_constant_requires_explicit_literal():
    with pytest.raises(CompactPlanError, match="Bare string"):
        expand_expression(["eq", ["s0", "code"], "TX-A"])
    expression = expand_expression(["eq", ["s0", "code"], {"kind": "literal", "value": "TX-A"}])
    assert expression["args"][0]["kind"] == "column"
    assert expression["args"][1] == {"kind": "literal", "value": "TX-A"}


@pytest.mark.parametrize("operation", ["rows", "filter", "aggregate"])
def test_values_through_real_compilation_execution_and_json(values_source, operation):
    backend, schema, connector, frames = values_source
    plan = RequirementExtractor(Proposals(proposal(operation))).propose("analysis", schema)
    report, _ = verify_plan(plan, schema, "analysis")
    assert report.verified, report.model_dump()
    if backend == "sql":
        artifact = SQLCompiler().compile(plan, schema)
        verify_sql_artifact(artifact, plan, schema)
        result = SQLExecutor(connector).execute(artifact.query, schema=schema["sql"]["databases"]["values"])
    else:
        artifact = DataFrameCompiler().compile(plan, schema)
        verify_dataframe_artifact(artifact, plan, schema)
        result = DataFrameCompiler().execute(artifact, frames, schema, max_rows=100)
    # This is the actual JSON encoding used by the SSE answer endpoint.
    rows = json.loads(json.dumps(result, default=str))["rows"]
    if operation == "aggregate":
        assert rows == [{"total": 6}]
    else:
        assert [row["code"] for row in rows] == (["TX-A", "TX-B"] if operation == "filter" else ["TX-A", "TX-B", "TX-C"])
        assert [row["units"] for row in rows] == ([3, 2] if operation == "filter" else [3, 2, 1])
        assert rows[0]["price"] == 450.5
        assert rows[0]["day"].startswith("2025-01-02")
        assert rows[1]["day"] is None
        assert isinstance(rows[0]["units"], int)
        if operation == "rows":
            assert rows[2]["price"] is None


def test_engine_repairs_column_name_strings_before_execution(values_source):
    backend, schema, connector, frames = values_source
    provider = Proposals(proposal(corrupt=True), proposal())
    _, result, metrics = ReasoningEngine(provider).run(
        "analysis", schema, {"values": connector} if connector else {}, frames if backend == "excel" else {})
    assert provider.calls == 2
    assert metrics["malformed_proposals"] == 1
    assert result["verification"]["status"] == "VERIFIED", result
    assert result["rows"][0]["code"] == "TX-A"
    assert result["rows"][0]["units"] == 3
    render_result(result)


def test_invalid_column_reference_is_still_rejected(values_source):
    _, schema, _, _ = values_source
    payload = proposal()
    payload["nodes"][0]["expressions"]["code"] = ["s0", "missing"]
    plan = RequirementExtractor(Proposals(payload)).propose("analysis", schema)
    report, _ = verify_plan(plan, schema, "analysis")
    assert not report.verified


def render_result(result):
    root = Path(__file__).resolve().parents[1]
    rendered = subprocess.run(["node", str(root / "frontend/tests/render-result.mjs")],
                              input=json.dumps(result, default=str), capture_output=True,
                              text=True, cwd=root / "frontend", timeout=30)
    assert rendered.returncode == 0, rendered.stderr
    class Cells(HTMLParser):
        def __init__(self):
            super().__init__()
            self.inside = False
            self.values = []
        def handle_starttag(self, tag, attrs):
            if tag == "td": self.inside = True
        def handle_endtag(self, tag):
            if tag == "td": self.inside = False
        def handle_data(self, value):
            if self.inside: self.values.append(value)
    cells = Cells()
    cells.feed(rendered.stdout)
    assert "TX-A" in cells.values
    assert "3" in cells.values
    assert "450.50" in cells.values
    assert "code" not in cells.values
