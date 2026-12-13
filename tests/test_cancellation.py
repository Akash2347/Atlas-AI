from __future__ import annotations

import sys
import threading
import types

import pytest

from agent.cancellation import cancellation_scope, CancelledGeneration, check_cancelled


def test_cancellation_scope_is_thread_local_and_resets():
    event = threading.Event()
    with cancellation_scope(event):
        check_cancelled()
        event.set()
        with pytest.raises(CancelledGeneration):
            check_cancelled()
    check_cancelled()


def test_ollama_stream_stops_before_consuming_more_tokens(monkeypatch):
    event = threading.Event()
    class Stream:
        def __init__(self):
            self.n = 0
            self.closed = False
        def __iter__(self):
            return self
        def __next__(self):
            if self.n == 2:
                raise StopIteration
            self.n += 1
            if self.n == 1:
                event.set()
            return {"message": {"content": "part"}}
        def close(self):
            self.closed = True
    stream = Stream()
    fake = types.ModuleType("ollama")
    class Client:
        def __init__(self, **kwargs):
            pass
        def chat(self, **kwargs):
            assert kwargs["stream"] is True
            return stream
    fake.Client = Client
    monkeypatch.setitem(sys.modules, "ollama", fake)
    # Import the provider only after replacing the Ollama module.
    sys.modules.pop("agent.llm_provider", None)
    from agent.llm_provider import LLMProvider
    provider = LLMProvider()
    with cancellation_scope(event):
        with pytest.raises(CancelledGeneration):
            provider.generate_sql("system", "question")
    assert stream.closed
    assert stream.n == 1


def test_ollama_stream_reconstructs_complete_json(monkeypatch):
    fake = types.ModuleType("ollama")
    class Client:
        def __init__(self, **kwargs): pass
        def chat(self, **kwargs):
            assert kwargs["stream"] is True
            return iter([{"message": {"content": '{"source":'}},
                         {"message": {"content": '"sql"}'}}])
    fake.Client = Client
    monkeypatch.setitem(sys.modules, "ollama", fake)
    sys.modules.pop("agent.llm_provider", None)
    from agent.llm_provider import LLMProvider
    assert LLMProvider().generate_sql("system", "question") == '{"source":"sql"}'
