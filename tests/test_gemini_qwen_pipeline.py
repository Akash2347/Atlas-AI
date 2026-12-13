import sqlite3
import json
from email.message import Message
from urllib.error import HTTPError

import pandas as pd
import pytest

from agent.gemini_qwen_pipeline import AtlasPipeline, AMDTokenLabClient, GeminiClient, GeminiSQLGenerator, ModelGatewayError, NVIDIAClient, ResultInterpreter, SQLVerifier, _active_analysis_context
import agent.gemini_qwen_pipeline as gateway
from agent.schemas import SQLQuery
from agent.runtime.execution_budget import ExecutionBudget, active_budget


class FakeConnector:
    connection_id = "source"
    database_name = "runtime"
    label = "runtime"
    dialect = "sqlite"
    parameter_style = "named"

    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("CREATE TABLE records (kind TEXT, value INTEGER)")
        self.connection.executemany("INSERT INTO records VALUES (?, ?)", [("a", 2), ("a", 3), ("b", 4)])
        self.connection.commit()

    def get_schema_metadata(self):
        return {"tables": {"records": {"columns": {
            "kind": {"type": "TEXT", "nullable": True},
            "value": {"type": "INTEGER", "nullable": True},
        }}}, "relationships": [], "dialect": "sqlite", "parameter_style": "named"}

    def iter_select(self, sql, params=None, *, batch_size=None):
        cursor = self.connection.execute(sql, {f"p{i}": value for i, value in enumerate(params or [])})
        columns = [item[0] for item in cursor.description]
        while rows := cursor.fetchmany(batch_size or 500):
            yield {"columns": columns, "rows": [dict(zip(columns, row)) for row in rows]}


class FakeGemini:
    def generate_json(self, system, user):
        if "Review whether" in system:
            return {"satisfied": True, "feedback": []}
        return {"source_id": "source", "sql": "SELECT kind, SUM(value) AS total FROM records GROUP BY kind", "parameters": []}


class FakeFileGemini(FakeGemini):
    def generate_json(self, system, user):
        if "Review whether" in system:
            return {"satisfied": True, "feedback": []}
        return {"source_id": "book::sheet", "sql": 'SELECT kind, SUM(value) AS total FROM "book::sheet" GROUP BY kind', "parameters": []}


class FakeQwen:
    def generate_json(self, system, user):
        if "schema evidence" in system:
            return {"hints": {}, "unresolved": []}
        return {"answer": "The groups total 5 and 4.",
                "description": "The result contains one row per kind with its aggregated total, allowing the returned groups to be compared.",
                "visualization": {
            "recommended": True, "chart_type": "bar", "title": "Totals",
            "x_axis": "kind", "y_axis": "total", "series": [], "reason": "Comparison",
        }}


def test_dynamic_gemini_qwen_workflow_executes_verified_sql():
    connector = FakeConnector()
    physical = {"sql": {"databases": {"source": {
        **connector.get_schema_metadata(), "database_id": "source", "database_name": "runtime", "label": "runtime",
    }}}, "excel": {}}
    pipeline = AtlasPipeline({"source": connector}, {}, qwen=FakeQwen(), gemini=FakeGemini())

    plan, result, _ = pipeline.run("Compare totals by kind", physical, owner="test", scope="test")

    assert plan.answer.startswith("The groups")
    assert result["verification"]["status"] == "VERIFIED"
    assert {row["total"] for row in result["rows"]} == {4, 5}
    assert result["visualization"]["recommended"] is True
    assert result["visualization"]["x_axis"] == "kind"
    assert "one row per kind" in result["description"]


def test_sql_generator_extracts_gemini_response():
    provider = FakeGemini()
    query = GeminiSQLGenerator(provider).generate("Compare totals by kind", {
        "sql": {"databases": {"source": {"dialect": "sqlite", "tables": {"records": {"columns": {"kind": {}, "value": {}}}}}}},
        "excel": {},
    })
    assert query.database_id == "source" and query.sql.startswith("SELECT")


def test_programming_type_error_is_not_retried_or_misclassified():
    class BrokenGemini(FakeGemini):
        def generate_json(self, system, user):
            raise TypeError("programming bug")

    connector = FakeConnector()
    physical = {"sql": {"databases": {"source": {**connector.get_schema_metadata(), "database_id": "source"}}}, "excel": {}}
    pipeline = AtlasPipeline({"source": connector}, {}, qwen=FakeQwen(), gemini=BrokenGemini())
    _, result, _ = pipeline.run("Compare totals by kind", physical, owner="test", scope="test")
    assert result["error"]["code"] == "SQL_GENERATION_PROGRAMMING_ERROR"
    assert result["performance"]["sql_generation_attempts"] == 1


def test_pipeline_records_verification_and_evaluation_spans_without_double_counting():
    connector = FakeConnector()
    physical = {"sql": {"databases": {"source": {**connector.get_schema_metadata(), "database_id": "source"}}}, "excel": {}}
    budget = ExecutionBudget(max_reasoning_calls=3, max_sql_calls=3)
    token = active_budget.set(budget)
    try:
        AtlasPipeline({"source": connector}, {}, qwen=FakeQwen(), gemini=FakeGemini()).run("Compare totals by kind", physical, owner="test", scope="test")
    finally:
        active_budget.reset(token)
    assert {"sql_verification", "sql_evaluation", "sql_execution", "qwen_interpretation"} <= budget.stages.keys()
    assert budget.stages["sql_evaluation"] >= 0


def test_verifier_rejects_unverified_identifiers_before_execution():
    schema = {"sql": {"databases": {"source": {
        "dialect": "sqlite", "tables": {"records": {"columns": {"value": {"type": "INTEGER"}}}},
        "relationships": [],
    }}}, "excel": {}}
    with pytest.raises(Exception, match="column"):
        SQLVerifier().verify(SQLQuery(database_id="source", sql="SELECT missing FROM records"), schema)


def test_verifier_normalizes_recognized_foreign_dialect_before_schema_checks():
    schema = {"sql": {"databases": {"source": {
        "dialect": "mssql", "tables": {"records": {"columns": {"value": {"type": "INTEGER"}}}},
        "relationships": [],
    }}}, "excel": {}}
    verified = SQLVerifier().verify(SQLQuery(database_id="source", sql="SELECT value FROM records LIMIT 1"), schema)
    assert "TOP 1" in verified.sql.upper()


def test_file_source_uses_python_execution_after_sql_verification():
    frame = pd.DataFrame({"kind": ["a", "b"], "value": [2, 4]})
    physical = {"sql": {"databases": {}}, "excel": {"book::sheet": {
        "source": "book::sheet", "type": "spreadsheet", "columns": {
            "kind": {"type": "str"}, "value": {"type": "int64"},
        },
    }}}
    pipeline = AtlasPipeline({}, {"book::sheet": frame}, qwen=FakeQwen(), gemini=FakeFileGemini())
    _, result, _ = pipeline.run("Compare values by kind", physical, owner="test", scope="file")
    assert result["verification"]["status"] == "VERIFIED"
    assert {row["total"] for row in result["rows"]} == {2, 4}


def test_result_description_is_separate_and_uses_dataset_context():
    class DescribingQwen:
        def generate_json(self, system, user):
            assert '"question": "Compare values"' in user
            assert '"columns": ["kind", "value"]' in user
            assert '"result_dimensions": {"rows": 2, "columns": 2}' in user
            return {"answer": "The values are 2 and 4.", "description": "The result contains two returned records with a categorical kind and numeric value.", "visualization": {}}

    answer, description, _, limitations = ResultInterpreter(DescribingQwen()).interpret(
        "Compare values", SQLQuery(sql="SELECT kind, value FROM records", database_id="source"),
        {"columns": ["kind", "value"], "rows": [{"kind": "a", "value": 2}, {"kind": "b", "value": 4}]},
    )
    assert answer == "The values are 2 and 4."
    assert "categorical kind" in description
    assert not limitations


def test_invalid_qwen_description_is_explicitly_exposed():
    class InvalidQwen:
        def generate_json(self, system, user):
            return {"answer": "The result has 1 record.", "description": ""}

    _, description, _, limitations = ResultInterpreter(InvalidQwen()).interpret(
        "Show records", SQLQuery(sql="SELECT value FROM records", database_id="source"),
        {"columns": ["value"], "rows": [{"value": 1}]},
    )
    assert description == ""
    assert limitations == ["Additional interpretation was unavailable; the answer is based on the returned rows."]


def test_entity_only_answer_uses_deterministic_recovery_without_another_qwen_request():
    class RecoveringQwen:
        def __init__(self): self.calls = 0
        def generate_json(self, system, user):
            self.calls += 1
            return {"answer": "The Amaranthe", "description": "Returned project totals.", "visualization": {}}

    qwen = RecoveringQwen()
    answer, _, _, _ = ResultInterpreter(qwen).interpret(
        "And from The Amaranthe?", SQLQuery(sql="SELECT project, profit FROM records", database_id="source"),
        {"columns": ["Project", "Profit"], "rows": [{"Project": "The Amaranthe", "Profit": -4}]},
    )
    assert "loss of ₹4" in answer
    assert qwen.calls == 1


def test_failed_interpretation_retry_uses_grounded_deterministic_answer():
    class EntityOnlyQwen:
        def generate_json(self, system, user):
            return {"answer": "The Amaranthe", "description": "Returned project totals.", "visualization": {}}

    answer, _, _, _ = ResultInterpreter(EntityOnlyQwen()).interpret(
        "How much profit did we make from The Amaranthe?", SQLQuery(sql="SELECT project, profit FROM records", database_id="source"),
        {"columns": ["Project", "Profit"], "rows": [{"Project": "The Amaranthe", "Profit": -4}]},
    )
    assert answer != "The Amaranthe"
    assert "loss" in answer


@pytest.mark.parametrize(
    "question, rows, answer",
    [
        ("How much profit did we make from a project in 2023?",
         [{"Project Name": "Project A", "Total Sales Value": 10, "Total Estimated Cost": 14, "Profit": -4}],
         "Project A recorded an estimated loss of 4 in 2023."),
        ("Group bookings by year and month, then show booking counts for each project.",
         [{"Project": "Project A", "Year": 2023, "Month": 1, "Bookings": 5},
          {"Project": "Project B", "Year": 2023, "Month": 1, "Bookings": 8}],
         "The returned bookings are grouped by project, year and month; Project B has the higher count in the returned period."),
    ],
)
def test_result_interpretation_keeps_direct_answer_separate_from_description(question, rows, answer):
    class Qwen:
        model = "qwen-test"

        def generate_json(self, system, user):
            assert "Choose the answer style" in system
            return {"answer": answer, "description": "The result is grounded in the returned records.",
                    "answer_style": "direct" if len(rows) == 1 else "analytical", "visualization": {}}

    direct, description, _, limitations = ResultInterpreter(Qwen()).interpret(
        question, SQLQuery(sql="SELECT verified_values", database_id="source"),
        {"columns": list(rows[0]), "rows": rows},
    )
    assert direct == answer
    assert description.startswith("The result")
    assert not limitations


def test_gemini_missing_model_is_a_permanent_configuration_error():
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret", model="").generate_json("system", "user")
    assert caught.value.category == "configuration"
    assert not caught.value.retryable


def test_gemini_authentication_error_is_not_retried(monkeypatch):
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        headers = Message()
        raise HTTPError("https://example.invalid", 401, "bad key", headers, None)

    monkeypatch.setattr(gateway, "urlopen", fail)
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret-key", model="gemini-test").generate_json("system", "user")
    assert len(calls) == 1
    assert caught.value.category == "authentication"
    assert caught.value.__cause__ is not None


def _gemini_response(value=None):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self):
            return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps(value or {"ok": True})}]}}]}).encode()
    return Response()


def _gemini_http_error(status=503, provider_code="UNAVAILABLE", retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    body = json.dumps({"error": {"status": provider_code, "message": "temporary failure"}}).encode()
    return HTTPError("https://example.invalid", status, "provider failure", headers, None), body


def test_primary_succeeds_without_fallback(monkeypatch):
    seen = []
    monkeypatch.setattr(gateway, "urlopen", lambda request, **kwargs: (seen.append(request.full_url) or _gemini_response()))
    client = GeminiClient(api_key="secret", model="primary", fallback_models=("fallback",), max_retries_per_model=1)
    assert client.generate_json("system", "user") == {"ok": True}
    assert len(seen) == 1 and "/primary:" in seen[0]
    assert client.last_successful_model == "primary"


def test_primary_exhaustion_falls_back_to_first_model(monkeypatch):
    calls = []

    def request(request, **kwargs):
        calls.append(request.full_url)
        if "/primary:" in request.full_url:
            exc, body = _gemini_http_error()
            exc.read = lambda: body
            raise exc
        return _gemini_response({"source": "fallback"})

    monkeypatch.setattr(gateway, "urlopen", request)
    client = GeminiClient(api_key="secret", model="primary", fallback_models=("fallback-1", "fallback-2"),
                          max_retries_per_model=1, retry_base_delay=0, retry_max_delay=0)
    assert client.generate_json("system", "user") == {"source": "fallback"}
    assert sum("/primary:" in url for url in calls) == 2
    assert sum("/fallback-1:" in url for url in calls) == 1
    assert client.last_successful_model == "fallback-1"


def test_fallback_chain_exhaustion_and_deduplication(monkeypatch):
    calls = []

    def fail(request, **kwargs):
        calls.append(request.full_url)
        exc, body = _gemini_http_error()
        exc.read = lambda: body
        raise exc

    monkeypatch.setattr(gateway, "urlopen", fail)
    client = GeminiClient(api_key="secret", model="primary", fallback_models=("primary", "fallback-1", "fallback-1", "fallback-2"),
                          max_retries_per_model=0, retry_base_delay=0, retry_max_delay=0)
    with pytest.raises(ModelGatewayError) as caught:
        client.generate_json("system", "user")
    assert caught.value.category == "fallback_exhausted"
    assert caught.value.attempted_models == ("primary", "fallback-1", "fallback-2")
    assert len(calls) == 3


def test_permanent_error_does_not_fallback(monkeypatch):
    def fail(request, **kwargs):
        exc, body = _gemini_http_error(401, "UNAUTHENTICATED")
        exc.read = lambda: body
        raise exc

    calls = []
    monkeypatch.setattr(gateway, "urlopen", lambda request, **kwargs: (calls.append(request.full_url) or fail(request, **kwargs)))
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret", model="primary", fallback_models=("fallback",), max_retries_per_model=2).generate_json("system", "user")
    assert caught.value.category == "authentication"
    assert len(calls) == 1


def test_fallback_can_be_disabled(monkeypatch):
    def fail(request, **kwargs):
        exc, body = _gemini_http_error()
        exc.read = lambda: body
        raise exc

    calls = []
    monkeypatch.setattr(gateway, "urlopen", lambda request, **kwargs: (calls.append(request.full_url) or fail(request, **kwargs)))
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret", model="primary", fallback_models=("fallback",), fallback_enabled=False,
                     max_retries_per_model=0).generate_json("system", "user")
    assert caught.value.category == "fallback_exhausted"
    assert len(calls) == 1


def test_rate_limit_retry_respects_retry_after(monkeypatch):
    delays = []
    calls = []

    def request(url, **kwargs):
        calls.append(url.full_url)
        if len(calls) == 1:
            exc, body = _gemini_http_error(429, "RATE_LIMITED", retry_after=3)
            exc.read = lambda: body
            raise exc
        return _gemini_response()

    monkeypatch.setattr(gateway, "urlopen", request)
    client = GeminiClient(api_key="secret", model="primary", max_retries_per_model=1,
                          retry_base_delay=1, retry_max_delay=8, sleep_fn=delays.append)
    assert client.generate_json("system", "user") == {"ok": True}
    assert delays == [3.0]
    assert len(calls) == 2


def test_nvidia_client_uses_nim_chat_completions_and_final_content(monkeypatch):
    seen = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self):
            return json.dumps({"choices": [{"message": {
                "reasoning_content": "SELECT this reasoning is never executable",
                "content": '{"source_id":"source","sql":"SELECT 1","parameters":[]}',
            }}]}).encode()

    def request(req, **kwargs):
        seen["url"] = req.full_url
        seen["payload"] = json.loads(req.data)
        seen["auth"] = req.headers.get("Authorization")
        return Response()

    monkeypatch.setattr(gateway, "urlopen", request)
    result = NVIDIAClient(api_key="secret", base_url="https://nim.example/v1", model="z-ai/glm-5.3").generate_json("system", "user")
    assert result["sql"] == "SELECT 1"
    assert seen["url"] == "https://nim.example/v1/chat/completions"
    assert seen["payload"]["model"] == "z-ai/glm-5.3"
    assert seen["payload"]["messages"] == [{"role": "system", "content": "system"}, {"role": "user", "content": "user"}]
    assert seen["auth"] == "Bearer secret"


def test_nvidia_empty_content_does_not_use_reasoning(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self):
            return json.dumps({"choices": [{"message": {"reasoning_content": "SELECT 1", "content": ""}}]}).encode()

    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response())
    with pytest.raises(ModelGatewayError) as caught:
        NVIDIAClient(api_key="secret", model="z-ai/glm-5.3").generate_json("system", "user")
    assert caught.value.provider == "nvidia"
    assert caught.value.category == "malformed_response"


def test_nvidia_authentication_error_preserves_provider(monkeypatch):
    def fail(*args, **kwargs):
        exc, body = _gemini_http_error(401, "UNAUTHENTICATED")
        exc.read = lambda: body
        raise exc

    monkeypatch.setattr(gateway, "urlopen", fail)
    with pytest.raises(ModelGatewayError) as caught:
        NVIDIAClient(api_key="secret", model="z-ai/glm-5.3").generate_json("system", "user")
    assert caught.value.provider == "nvidia"
    assert caught.value.category == "authentication"


def test_gemini_transient_error_uses_bounded_retries(monkeypatch):
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        headers = Message()
        raise HTTPError("https://example.invalid", 503, "temporarily unavailable", headers, None)

    monkeypatch.setattr(gateway, "urlopen", fail)
    monkeypatch.setattr(gateway.time, "sleep", lambda _: None)
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret-key", model="gemini-test", fallback_models=()).generate_json("system", "user")
    assert len(calls) == 3
    assert caught.value.category == "fallback_exhausted"


def test_gemini_invalid_json_is_reported_as_malformed_response(monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return json.dumps({"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}).encode()

    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response())
    with pytest.raises(ModelGatewayError) as caught:
        GeminiClient(api_key="secret-key", model="gemini-test").generate_json("system", "user")
    assert caught.value.category == "malformed_response"
    assert caught.value.__cause__ is not None


def _amd_response(content='{"source_id":"source","sql":"SELECT 1","parameters":[]}'):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self):
            return json.dumps({"choices": [{"message": {"content": content}}],
                               "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5}}).encode()
    return Response()


def test_amd_token_lab_uses_configured_openai_wire_format(monkeypatch):
    seen = {}

    def request(req, **kwargs):
        seen["url"] = req.full_url
        seen["payload"] = json.loads(req.data)
        seen["auth"] = req.headers.get("Authorization")
        return _amd_response()

    monkeypatch.setattr(gateway, "urlopen", request)
    result = AMDTokenLabClient(api_key="secret", base_url="https://amd.example/v1", model="gemma-test").generate_json("system", "user")
    assert result["sql"] == "SELECT 1"
    assert seen == {"url": "https://amd.example/v1/chat/completions",
                    "payload": {"model": "gemma-test", "messages": [{"role": "system", "content": "system"}, {"role": "user", "content": "user"}], "temperature": 0.0, "max_tokens": 4096, "stream": False},
                    "auth": "Bearer secret"}


def test_amd_missing_configuration_and_unsupported_tools_are_clear():
    with pytest.raises(ModelGatewayError, match="AMD Token Lab is not configured") as caught:
        AMDTokenLabClient(api_key="", model="").generate_json("system", "user")
    assert caught.value.category == "configuration"
    client = AMDTokenLabClient(api_key="secret", model="gemma-test")
    with pytest.raises(ModelGatewayError, match="tool calling") as caught:
        client.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function"}])
    assert caught.value.category == "unsupported_capability"


@pytest.mark.parametrize("status,category", [(401, "authentication"), (403, "authentication"), (429, "rate_limit"), (500, "temporary_provider_error")])
def test_amd_http_errors_are_categorized_and_retried_when_transient(monkeypatch, status, category):
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        exc, body = _gemini_http_error(status, "RATE_LIMITED" if status == 429 else "FAILED")
        exc.read = lambda: body
        raise exc

    monkeypatch.setattr(gateway, "urlopen", fail)
    monkeypatch.setattr(gateway.time, "sleep", lambda _: None)
    with pytest.raises(ModelGatewayError) as caught:
        AMDTokenLabClient(api_key="secret", model="gemma-test").generate_json("system", "user")
    assert caught.value.category == category
    assert len(calls) == (1 if status in {401, 403} else 3)


def test_amd_is_registered_without_affecting_existing_provider_names():
    assert isinstance(AtlasPipeline({}, {}, qwen=FakeQwen(), provider="amd", model="gemma-test").sql_provider, AMDTokenLabClient)


def test_terse_followup_uses_persisted_successful_analysis_only():
    history = [{"role": "user", "content": "How much profit did we make from Casa Marina Villas?"},
               {"role": "assistant", "content": "Answer", "result": {
                   "sql": "SELECT SUM(value) FROM records WHERE kind = :p0", "columns": ["profit"],
                   "provenance": [{"source_id": "source"}], "rows": [{"profit": 99}],
               }}]
    active = _active_analysis_context("And from Greenwood Enclave?", history)
    assert active["previous_question"].startswith("How much profit")
    assert active["source_id"] == "source"
    assert "rows" not in active and active["executed_sql"].startswith("SELECT")
    assert not _active_analysis_context("What is customer 104's email?", history)
