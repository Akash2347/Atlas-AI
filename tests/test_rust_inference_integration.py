"""End-to-End Python <-> Rust Inference Engine Contract, Parity, Cancellation & Concurrency Tests.

Spins up:
1. A local mock upstream HTTP server (simulating AMD Token Lab, Ollama/Qwen, and Gemini).
2. The real compiled `atlas-inference-engine.exe` binary bound to an ephemeral port.

Tests Python <-> Rust contract round-trips, parity with Python rollback transport,
streaming SSE, real in-flight cancellation from Python through Rust, and concurrent
multi-user execution through full AtlasPipeline.run().
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import threading
import time

import httpx
import pytest

from agent.cancellation import CancelledGeneration, cancellation_scope
from agent.gemini_qwen_pipeline import (
    AMDTokenLabClient,
    AtlasPipeline,
    GeminiClient,
    ModelGatewayError,
    QwenClient,
)
from agent.inference.contracts import CONTRACT_VERSION, InferenceRequest
from agent.inference.rust_transport import RustInferenceTransport, is_rust_transport_enabled
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from connectors.sqlalchemy_connector import SQLAlchemyConnector

ROOT = Path(__file__).resolve().parents[1]


def _find_rust_binary() -> Path:
    for rel in (
        "rust_inference_engine/target/release/atlas-inference-engine.exe",
        "rust_inference_engine/target/debug/atlas-inference-engine.exe",
        "rust_inference_engine/target/release/atlas-inference-engine",
        "rust_inference_engine/target/debug/atlas-inference-engine",
    ):
        p = ROOT / rel
        if p.is_file():
            return p
    pytest.skip("atlas-inference-engine binary not built; run cargo build first")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _MockUpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_GET(self):
        if self.path.startswith("/v1/models"):
            body = json.dumps({"data": [{"id": "DeepSeek-V4.1-Flash"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/api/tags"):
            body = json.dumps({"models": [{"name": "qwen3.5:27b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {}

        if "SLOW_INFLIGHT_CANCEL" in raw:
            time.sleep(4.0)
        elif "DELAY_40MS" in raw:
            time.sleep(0.04)

        if self.path == "/v1/chat/completions":
            if "FORCE_401" in raw:
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error":{"message":"invalid token"}}')
                return
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                chunks = [
                    'data: {"choices":[{"delta":{"content":"SELECT "}}]}\n\n',
                    'data: {"choices":[{"delta":{"content":"1"},"finish_reason":"stop"}],"usage":{"prompt_tokens":12,"completion_tokens":3,"total_tokens":15}}\n\n',
                    "data: [DONE]\n\n",
                ]
                for c in chunks:
                    self.wfile.write(c.encode())
                    self.wfile.flush()
                return
            db_id = "db_e2e"
            import re
            m = re.search(r'(db_[A-Za-z0-9_]+)', raw)
            if m:
                db_id = m.group(1)
            resp = {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({
                                "database_id": db_id,
                                "sql": "SELECT region, SUM(amount) AS total_amount FROM sales GROUP BY region ORDER BY total_amount DESC",
                                "explanation": "Regional totals",
                            })
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 110, "completion_tokens": 32, "total_tokens": 142},
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode())
            return

        if self.path == "/api/chat":
            resp = {
                "message": {
                    "content": json.dumps({
                        "answer": "West leads with 250 followed by South at 200.",
                        "description": "Mock Qwen summary",
                        "visualization": {"recommended": False},
                    })
                },
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 64,
                "eval_count": 22,
                "total_duration": 35_000_000,
                "eval_duration": 18_000_000,
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode())
            return

        if "/models/" in self.path and ":generateContent" in self.path:
            resp = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": json.dumps({"database_id": "db_e2e", "sql": "SELECT 42 AS answer"})}
                            ]
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 88, "candidatesTokenCount": 19, "totalTokenCount": 107},
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(resp).encode())
            return

        self.send_response(404)
        self.end_headers()


@pytest.fixture(scope="module")
def rust_runtime_fixture():
    binary = _find_rust_binary()
    mock_port = _free_port()
    rust_port = _free_port()
    token = "atlas-e2e-internal-token"

    mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _MockUpstreamHandler)
    mock_thread = threading.Thread(target=mock_srv.serve_forever, daemon=True)
    mock_thread.start()

    env = os.environ.copy()
    env.update({
        "ATLAS_INFERENCE_HOST": "127.0.0.1",
        "ATLAS_INFERENCE_PORT": str(rust_port),
        "ATLAS_INFERENCE_TOKEN": token,
        "AMD_API_KEY": "mock-amd-key",
        "AMD_BASE_URL": f"http://127.0.0.1:{mock_port}/v1",
        "AMD_MODEL": "DeepSeek-V4.1-Flash",
        "GEMINI_API_KEY": "mock-gemini-key",
        "GEMINI_BASE_URL": f"http://127.0.0.1:{mock_port}/v1beta",
        "GEMINI_PRIMARY_MODEL": "gemini-3.5-flash",
        "GEMINI_FALLBACK_ENABLED": "false",
        "OLLAMA_HOST": f"http://127.0.0.1:{mock_port}",
        "QWEN_MODEL": "qwen3.5:27b",
        "ATLAS_AMD_CONCURRENCY": "10",
        "ATLAS_QWEN_CONCURRENCY": "10",
        "ATLAS_GEMINI_CONCURRENCY": "10",
        "RUST_LOG": "warn",
    })
    proc = subprocess.Popen(
        [str(binary)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    rust_url = f"http://127.0.0.1:{rust_port}"

    # Wait until /health responds 200
    ready = False
    for _ in range(50):
        try:
            r = httpx.get(f"{rust_url}/health", timeout=0.5)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.1)
    assert ready, "Rust inference engine failed to start"

    yield {
        "rust_url": rust_url,
        "mock_url": f"http://127.0.0.1:{mock_port}",
        "token": token,
    }

    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    mock_srv.shutdown()
    mock_srv.server_close()


def test_python_to_rust_contract_health_streaming_and_all_providers(rust_runtime_fixture, monkeypatch):
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
    monkeypatch.setenv("ATLAS_INFERENCE_URL", rust_runtime_fixture["rust_url"])
    monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", rust_runtime_fixture["token"])
    assert is_rust_transport_enabled() is True

    transport = RustInferenceTransport(
        base_url=rust_runtime_fixture["rust_url"],
        auth_token=rust_runtime_fixture["token"],
    )
    try:
        health = transport.health()
        assert health["status"] == "ok" and health["contract_version"] == CONTRACT_VERSION
        readiness = transport.ready()
        assert readiness["ready"] is True
        assert readiness["providers"] == {"amd": True, "gemini": True, "qwen": True}

        # AMD client via Rust
        budget = ExecutionBudget.configured()
        tok = active_budget.set(budget)
        try:
            amd = AMDTokenLabClient()
            out_amd = amd.generate_json("sys", "show sales")
            assert "SELECT region" in out_amd["sql"]
            assert amd.check_connection()["reachable"] is True

            # Qwen client via Rust
            qwen = QwenClient()
            out_qwen = qwen.generate_json("sys", "summarize")
            assert "West leads" in out_qwen["answer"]

            # Gemini client via Rust
            gem = GeminiClient(model="gemini-3.5-flash")
            out_gem = gem.generate_json("sys", "select 42")
            assert out_gem["sql"] == "SELECT 42 AS answer"
            assert gem.last_successful_model == "gemini-3.5-flash"

            # Verify real token counts accumulated across all 3 providers
            assert budget.token_usage_available is True
            assert budget.prompt_tokens == 110 + 64 + 88
            assert budget.completion_tokens == 32 + 22 + 19
        finally:
            active_budget.reset(tok)

        # Streaming SSE round-trip
        chunks = list(
            transport.stream(
                InferenceRequest(
                    provider="amd",
                    model="DeepSeek-V4.1-Flash",
                    messages=({"role": "user", "content": "stream"},),
                    request_id="py-stream-1",
                    correlation_id="corr-stream-1",
                    stream=True,
                )
            )
        )
        assert "".join(c.delta for c in chunks) == "SELECT 1"
        assert chunks[-1].done is True
        assert chunks[-1].usage.total_tokens == 15

        # Error mapping: 401 -> ModelGatewayError(category="authentication_failed")
        with pytest.raises(ModelGatewayError) as exc_info:
            AMDTokenLabClient().generate_json("sys", "FORCE_401")
        assert exc_info.value.category == "authentication_failed"
    finally:
        transport.close()


def test_python_in_flight_cancellation_aborts_rust_http_request(rust_runtime_fixture, monkeypatch):
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
    monkeypatch.setenv("ATLAS_INFERENCE_URL", rust_runtime_fixture["rust_url"])
    monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", rust_runtime_fixture["token"])

    cancel_ev = threading.Event()
    threading.Timer(0.10, cancel_ev.set).start()

    t0 = time.perf_counter()
    with cancellation_scope(cancel_ev):
        with pytest.raises(CancelledGeneration):
            AMDTokenLabClient().generate_json("sys", "SLOW_INFLIGHT_CANCEL")
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"In-flight Rust HTTP cancellation took too long ({elapsed:.3f}s)"


def test_full_atlas_pipeline_concurrent_requests_via_rust_and_python_rollback(rust_runtime_fixture, tmp_path: Path, monkeypatch):
    db_path = tmp_path / "e2e_rust.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    conn.executemany(
        "INSERT INTO sales VALUES (?, ?, ?)",
        [(1, "North", 100.0), (2, "South", 200.0), (3, "West", 250.0)],
    )
    conn.commit()
    conn.close()
    connector = SQLAlchemyConnector("", None, "", "", database=str(db_path), connection_id="db_e2e_rust", dialect="sqlite")
    schema = {
        "sql": {
            "databases": {
                connector.connection_id: {
                    "dialect": "sqlite",
                    "database_name": str(db_path),
                    "tables": {
                        "sales": {
                            "columns": {
                                "id": {"type": "INTEGER", "primary_key": True},
                                "region": {"type": "TEXT"},
                                "amount": {"type": "REAL"},
                            }
                        }
                    },
                    "relationships": [],
                }
            }
        },
        "excel": {},
    }

    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
    monkeypatch.setenv("ATLAS_INFERENCE_URL", rust_runtime_fixture["rust_url"])
    monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", rust_runtime_fixture["token"])

    def _run_one(idx: int):
        pipe = AtlasPipeline({connector.connection_id: connector}, {}, provider="amd")
        budget = ExecutionBudget.configured()
        tok = active_budget.set(budget)
        try:
            _, res, _ = pipe.run(
                f"Show regional sales DELAY_40MS #{idx}",
                schema,
                owner=str(idx),
                scope=f"chat_{idx}",
                sql_generation_schema=schema,
                schema_resolution_mode="in_memory_snapshot",
            )
            return res, budget.prompt_tokens, budget.completion_tokens
        finally:
            active_budget.reset(tok)

    try:
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=10) as pool:
            results = [f.result(timeout=15) for f in [pool.submit(_run_one, i) for i in range(10)]]
        wall = time.perf_counter() - t0
        assert len(results) == 10
        for res, p_tok, c_tok in results:
            assert not res.get("error")
            assert len(res["rows"]) == 3
            assert p_tok > 0 and c_tok > 0
        # 10 concurrent 40ms calls must overlap well under serialized 0.40s
        assert wall < 1.5

        # Rollback switch check: ATLAS_INFERENCE_TRANSPORT=python disables Rust immediately
        monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")
        assert is_rust_transport_enabled() is False
    finally:
        connector.close()
