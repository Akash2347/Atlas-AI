import json
from email.message import Message
from urllib.error import HTTPError

import pytest

import agent.gemini_qwen_pipeline as gateway
from agent.gemini_qwen_pipeline import AtlasPipeline, ModelGatewayError, OpenAIClient


class Response:
    status = 200
    headers = {"x-request-id": "req_test"}

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps(self.body).encode()


def test_openai_requires_backend_configuration():
    with pytest.raises(ModelGatewayError) as caught:
        OpenAIClient(api_key="", model="").generate_json("system", "user")
    assert caught.value.category == "configuration"


def test_openai_responses_payload_and_json_extraction(monkeypatch):
    seen = {}

    def request(req, **kwargs):
        seen["url"] = req.full_url
        seen["payload"] = json.loads(req.data)
        seen["authorization"] = req.headers["Authorization"]
        return Response({"id": "resp_1", "status": "completed", "output": [{
            "type": "message", "content": [{"type": "output_text", "text": '{"source_id":"source","sql":"SELECT 1","parameters":[]}'}]
        }], "usage": {"input_tokens": 4, "output_tokens": 8, "total_tokens": 12}})

    monkeypatch.setattr(gateway, "urlopen", request)
    result = OpenAIClient(api_key="secret", base_url="https://api.openai.test/v1", model="gpt-test").generate_json("system", "user")
    assert result["sql"] == "SELECT 1"
    assert seen["url"] == "https://api.openai.test/v1/responses"
    assert seen["payload"] == {"model": "gpt-test", "instructions": "system\n\nReturn exactly one valid JSON object and no markdown or explanatory text. Use exactly the fields and value types required by the instructions; do not add dataset-specific fields.", "input": "user",
                                "max_output_tokens": 4096, "text": {"format": {"type": "json_object"}}}
    assert seen["authorization"] == "Bearer secret"


def test_openai_refusal_and_incomplete_responses_are_not_successes(monkeypatch):
    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response({
        "status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}]
    }))
    with pytest.raises(ModelGatewayError) as refusal:
        OpenAIClient(api_key="secret", model="gpt-test").generate_json("system", "user")
    assert refusal.value.category == "refusal"

    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response({"status": "incomplete"}))
    with pytest.raises(ModelGatewayError) as incomplete:
        OpenAIClient(api_key="secret", model="gpt-test").generate_json("system", "user")
    assert incomplete.value.category == "incomplete_response"


def test_openai_invalid_json_is_rejected_as_malformed(monkeypatch):
    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response({
        "status": "completed", "output_text": "not json"
    }))
    with pytest.raises(ModelGatewayError) as caught:
        OpenAIClient(api_key="secret", model="gpt-test").generate_json("system", "user")
    assert caught.value.category == "malformed_response"


def test_openai_structured_schema_format_and_instruction(monkeypatch):
    seen = {}

    def request(req, **kwargs):
        seen["payload"] = json.loads(req.data)
        return Response({"status": "completed", "output_text": '{"ok":true}'})

    monkeypatch.setattr(gateway, "urlopen", request)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    assert OpenAIClient(api_key="secret", model="gpt-test").generate_json("system", "user", response_schema=schema) == {"ok": True}
    assert "valid JSON object" in seen["payload"]["instructions"]
    assert seen["payload"]["text"]["format"] == {"type": "json_schema", "name": "atlas_response", "strict": True, "schema": schema}


def test_openai_plain_text_does_not_enable_json_mode(monkeypatch):
    seen = {}

    def request(req, **kwargs):
        seen["payload"] = json.loads(req.data)
        return Response({"status": "completed", "output_text": "plain text"})

    monkeypatch.setattr(gateway, "urlopen", request)
    assert OpenAIClient(api_key="secret", model="gpt-test").generate("system", "user") == "plain text"
    assert "text" not in seen["payload"]


def test_openai_model_discovery_and_pipeline_registration(monkeypatch):
    monkeypatch.setattr(gateway, "urlopen", lambda *args, **kwargs: Response({
        "data": [{"id": "gpt-z"}, {"id": "gpt-a"}, {"id": "gpt-z"}]
    }))
    client = OpenAIClient(api_key="secret", model="gpt-a")
    assert client.discover_models() == ["gpt-a", "gpt-z"]
    assert isinstance(AtlasPipeline({}, {}, qwen=object(), provider="openai", model="gpt-a").sql_provider, OpenAIClient)


@pytest.mark.parametrize("status,category", [(401, "authentication"), (429, "rate_limit"), (500, "temporary_provider_error")])
def test_openai_transient_and_auth_errors_use_shared_categories(monkeypatch, status, category):
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        error = HTTPError("https://api.openai.test/v1/responses", status, "failure", Message(), None)
        error.read = lambda: json.dumps({"error": {"code": "rate_limit"}}).encode()
        raise error

    monkeypatch.setattr(gateway, "urlopen", fail)
    monkeypatch.setattr(gateway.time, "sleep", lambda _: None)
    with pytest.raises(ModelGatewayError) as caught:
        OpenAIClient(api_key="secret", model="gpt-test").generate_json("system", "user")
    assert caught.value.category == category
    assert len(calls) == (1 if status == 401 else 3)
