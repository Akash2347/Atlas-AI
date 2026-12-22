"""Regression tests for progressive Qwen answer streaming without partial JSON leakage."""
from __future__ import annotations

from agent.gemini_qwen_pipeline import (
    ResultInterpreter,
    _AnswerFieldStreamExtractor,
    active_answer_stream,
)
from agent.schemas import SQLQuery


def test_answer_field_stream_extractor_emits_immediately_and_hides_json_and_other_fields():
    emitted: list[str] = []
    done_events: list[int] = []
    extractor = _AnswerFieldStreamExtractor(emitted.append, on_done=lambda: done_events.append(len(emitted)))

    # Simulate realistic token-by-token chunks split across keys, escapes, and unicode
    chunks = [
        '{"ans',
        'wer":',
        ' "Total sales reached ',
        '\\u20b942.5 Cr',
        ' across **5 projects**.\\n',
        '- Top: \\"Magnolia Crest\\"',
        '","description":"INTERNAL_DESC_MUST_NOT_STREAM",',
        '"visualization":{"recommended":true,"chart_type":"bar"}}',
    ]
    for ch in chunks:
        extractor.feed(ch)

    joined = "".join(emitted)
    assert len(emitted) >= 4  # streamed progressively, not buffered until the end
    assert emitted[0] == "Total sales reached "  # first content token emitted immediately
    assert len(done_events) == 1  # on_done fired exactly once at the closing quote of answer
    assert joined == 'Total sales reached ₹42.5 Cr across **5 projects**.\n- Top: "Magnolia Crest"'
    assert "INTERNAL_DESC_MUST_NOT_STREAM" not in joined
    assert "visualization" not in joined
    assert '{"answer"' not in joined


def test_result_interpreter_streams_answer_tokens_via_active_answer_stream():
    class _StreamingStubQwen:
        model = "qwen3.5:27b"

        def stream_json(self, system, user, *, on_answer_delta=None, max_tokens=None, keep_alive=None):
            raw = (
                '{"answer":"Magnolia Crest leads with ₹1.20 Cr in total sales.",'
                '"description":"Aggregated across 2 projects.",'
                '"visualization":{"recommended":true,"chart_type":"bar","x_axis":"project_name","y_axis":"total_sales"},'
                '"follow_up_suggestions":["Compare total sales across all projects."]}'
            )
            extractor = _AnswerFieldStreamExtractor(on_answer_delta)
            for i in range(0, len(raw), 7):
                extractor.feed(raw[i:i + 7])
            import json
            return json.loads(raw)

        def generate_json(self, system, user, **kwargs):
            raise AssertionError("generate_json should not be called when stream_json is active")

    interpreter = ResultInterpreter(_StreamingStubQwen())
    query = SQLQuery(sql="SELECT project_name, total_sales FROM projects", database_id="db1")
    result = {
        "rows": [
            {"project_name": "Magnolia Crest", "total_sales": 12000000},
            {"project_name": "Cedar Ridge", "total_sales": 8500000},
        ],
        "columns": ["project_name", "total_sales"],
        "row_count": 2,
        "total_row_count": 2,
    }

    received: list[str] = []
    token = active_answer_stream.set(received.append)
    try:
        answer, description, viz, _ = interpreter.interpret("Which project has the highest sales?", query, result)
    finally:
        active_answer_stream.reset(token)

    assert len(received) >= 3
    assert "".join(received) == "Magnolia Crest leads with ₹1.20 Cr in total sales."
    assert "Magnolia Crest" in answer
    assert description
    assert viz is not None


def test_qwen_client_stream_json_python_rollback_path_parses_headers_and_streams(monkeypatch):
    import json
    from unittest.mock import patch
    from agent.gemini_qwen_pipeline import QwenClient

    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")

    frames = [
        json.dumps({"message": {"content": '{"answer":"Revenue grew '}, "done": False}),
        json.dumps({"message": {"content": '18% YoY.","description":"Checked 2 rows."}'}, "done": True}),
    ]

    class _FakeResp:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_lines(self):
            yield from frames

    class _FakeClient:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def stream(self, method, url, *, json=None, headers=None):
            assert method == "POST"
            assert json["stream"] is True
            assert headers["Content-Type"] == "application/json"
            return _FakeResp()

    deltas: list[str] = []
    done_called: list[bool] = []
    with patch("httpx.Client", _FakeClient):
        parsed = QwenClient(host="http://127.0.0.1:11434", model="qwen3.5:27b").stream_json(
            "system",
            "user",
            on_answer_delta=deltas.append,
            on_answer_done=lambda: done_called.append(True),
        )

    assert "".join(deltas) == "Revenue grew 18% YoY."
    assert done_called == [True]
    assert parsed["answer"] == "Revenue grew 18% YoY."
    assert parsed["description"] == "Checked 2 rows."

