"""Final Validation Suite for Rust Inference Engine (Requirements 3, 4, 6, 8, 9).

Covers:
- Full Atlas analytical workloads through Rust (NL -> AMD SQL -> SQLVerifier -> SQLExecutor -> Qwen -> chart validation)
- Deterministic rejection of unsafe SQL returned through Rust (DROP/DELETE blocked)
- Schema understanding & email drafter routing through Rust + safe fallback
- Python vs. Rust transport parity on identical inputs
- Operational resilience: Rust down, wrong internal token, Rust crash & restart recovery, Python rollback
- Security checks: 401 auth rejection, 413 body limit, zero internal token leakage into frontend bundle
"""
from __future__ import annotations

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

from agent.gemini_qwen_pipeline import (
    AMDTokenLabClient,
    AtlasPipeline,
    ModelGatewayError,
    QwenClient,
)
from agent.inference.contracts import InferenceRequest
from agent.inference.rust_transport import RustInferenceTransport, is_rust_transport_enabled
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from email_service.drafter import generate_draft

ROOT = Path(__file__).resolve().parents[1]


def _rust_binary() -> Path:
    for rel in (
        "rust_inference_engine/target/release/atlas-inference-engine.exe",
        "rust_inference_engine/target/debug/atlas-inference-engine.exe",
    ):
        p = ROOT / rel
        if p.is_file():
            return p
    pytest.skip("Rust binary not built")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _AnalyticalMockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _send_json(self, code: int, obj: dict):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")

        if self.path == "/v1/chat/completions":
            if "UNSAFE_SQL_ATTACK" in raw:
                content = json.dumps({"database_id": "db_val", "sql": "DROP TABLE sales; SELECT 1"})
            elif "OFFLINE_TUNNEL_SIM" in raw:
                body = b"<html><body>The endpoint foo.ngrok-free.dev is offline. ERR_NGROK_3200</body></html>"
                self.send_response(404)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            else:
                content = json.dumps({
                    "database_id": "db_val",
                    "sql": "SELECT region, SUM(amount) AS total_sales FROM sales GROUP BY region ORDER BY total_sales DESC",
                    "explanation": "Regional revenue breakdown",
                })
            self._send_json(200, {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 140, "completion_tokens": 35, "total_tokens": 175},
            })
            return

        if self.path == "/api/chat":
            if "SUBJECT:" in raw or "email" in raw.lower():
                content = "SUBJECT: Regional Sales Summary\nBODY: West leads with 500 in sales followed by North at 300."
            else:
                content = json.dumps({
                    "answer": "West leads with 500 followed by North at 300.",
                    "description": "Total sales grouped by region.",
                    "visualization": {
                        "recommended": True,
                        "chart_type": "bar",
                        "category_field": "region",
                        "series": ["total_sales"],
                    },
                })
            self._send_json(200, {
                "message": {"content": content},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 80,
                "eval_count": 25,
                "total_duration": 30_000_000,
                "eval_duration": 15_000_000,
            })
            return

        self._send_json(404, {"error": {"message": "not found"}})


def _start_rust(binary: Path, port: int, mock_port: int, token: str, *, max_body: int = 1048576):
    env = os.environ.copy()
    env.update({
        "ATLAS_INFERENCE_HOST": "127.0.0.1",
        "ATLAS_INFERENCE_PORT": str(port),
        "ATLAS_INFERENCE_TOKEN": token,
        "ATLAS_INFERENCE_MAX_BODY_BYTES": str(max_body),
        "AMD_API_KEY": "val-amd-key",
        "AMD_BASE_URL": f"http://127.0.0.1:{mock_port}/v1",
        "AMD_MODEL": "DeepSeek-V4.1-Flash",
        "OLLAMA_HOST": f"http://127.0.0.1:{mock_port}",
        "QWEN_MODEL": "qwen3.5:27b",
        "RUST_LOG": "error",
    })
    proc = subprocess.Popen([str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if httpx.get(f"{url}/health", timeout=0.5).status_code == 200:
                return proc, url
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("Rust binary failed to start")


def _make_sales_db(path: Path) -> tuple[SQLAlchemyConnector, dict]:
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    conn.executemany("INSERT INTO sales VALUES (?, ?, ?)", [(1, "North", 300.0), (2, "West", 500.0)])
    conn.commit()
    conn.close()
    connector = SQLAlchemyConnector("", None, "", "", database=str(path), connection_id="db_val", dialect="sqlite")
    schema = {
        "sql": {
            "databases": {
                "db_val": {
                    "dialect": "sqlite",
                    "database_name": str(path),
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
    return connector, schema


def test_analytical_workload_parity_unsafe_sql_rejection_and_email_drafter(tmp_path: Path, monkeypatch):
    binary = _rust_binary()
    mock_port = _free_port()
    rust_port = _free_port()
    token = "final-val-secret-token"
    mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _AnalyticalMockHandler)
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()
    proc, rust_url = _start_rust(binary, rust_port, mock_port, token)
    connector, schema = _make_sales_db(tmp_path / "val.db")

    try:
        # 1. Run via Rust transport
        monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
        monkeypatch.setenv("ATLAS_INFERENCE_URL", rust_url)
        monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", token)

        pipe_rust = AtlasPipeline({connector.connection_id: connector}, {}, provider="amd")
        budget_r = ExecutionBudget.configured()
        tok = active_budget.set(budget_r)
        try:
            plan_r, res_r, _ = pipe_rust.run(
                "Show total sales by region",
                schema,
                owner="1",
                scope="chat_val",
                sql_generation_schema=schema,
                schema_resolution_mode="in_memory_snapshot",
            )
        finally:
            active_budget.reset(tok)

        assert not res_r.get("error")
        assert res_r["rows"] == [{"region": "West", "total_sales": 500.0}, {"region": "North", "total_sales": 300.0}]
        assert res_r["visualization"]["recommended"] is True
        assert res_r["visualization"]["chart_type"] == "bar"
        assert budget_r.prompt_tokens == 140 + 80
        assert budget_r.completion_tokens == 35 + 25

        # 2. Unsafe SQL returned via Rust MUST be deterministically rejected by SQLVerifier!
        _, res_unsafe, _ = pipe_rust.run(
            "UNSAFE_SQL_ATTACK",
            schema,
            owner="1",
            scope="chat_unsafe",
            sql_generation_schema=schema,
            schema_resolution_mode="in_memory_snapshot",
        )
        assert res_unsafe.get("error"), "Unsafe DROP TABLE SQL must be blocked even via Rust transport"
        assert res_unsafe["rows"] == []
        # Verify sales table is completely intact!
        assert len(connector.execute_select("SELECT * FROM sales")["rows"]) == 2

        # 3. Offline ngrok HTML 404 classified as provider_unavailable (NOT unavailable_model!)
        with pytest.raises(ModelGatewayError) as exc_ng:
            AMDTokenLabClient().generate_json("sys", "OFFLINE_TUNNEL_SIM")
        assert exc_ng.value.category == "provider_unavailable"

        # 4. Email drafter routes through Rust transport cleanly
        draft = generate_draft("Show total sales by region", res_r, answer=plan_r.answer, provider="ollama")
        assert draft["used_llm"] is True
        assert "Regional Sales Summary" in draft["subject"]

        # 5. Python rollback parity produces identical SQL & rows
        monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "python")
        assert is_rust_transport_enabled() is False
        pipe_py = AtlasPipeline(
            {connector.connection_id: connector},
            {},
            gemini=AMDTokenLabClient(api_key="val-amd-key", base_url=f"http://127.0.0.1:{mock_port}/v1", model="DeepSeek-V4.1-Flash"),
            qwen=QwenClient(host=f"http://127.0.0.1:{mock_port}", model="qwen3.5:27b"),
            provider="amd",
        )
        _, res_py, _ = pipe_py.run(
            "Show total sales by region",
            schema,
            owner="1",
            scope="chat_val_py",
            sql_generation_schema=schema,
            schema_resolution_mode="in_memory_snapshot",
        )
        assert res_py["rows"] == res_r["rows"]
        assert res_py["sql"] == res_r["sql"]
    finally:
        connector.close()
        proc.terminate()
        proc.wait(timeout=5)
        mock_srv.shutdown()
        mock_srv.server_close()


def test_operational_resilience_crash_restart_wrong_token_and_body_limit(monkeypatch):
    binary = _rust_binary()
    mock_port = _free_port()
    rust_port = _free_port()
    token = "resilience-secret-token"
    mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _AnalyticalMockHandler)
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()

    # 1. Rust service unavailable at startup -> clean provider_unavailable error (no crash, no silent fallback)
    monkeypatch.setenv("ATLAS_INFERENCE_TRANSPORT", "rust")
    monkeypatch.setenv("ATLAS_INFERENCE_URL", f"http://127.0.0.1:{rust_port}")
    monkeypatch.setenv("ATLAS_INFERENCE_TOKEN", token)
    with pytest.raises(ModelGatewayError) as exc_down:
        AMDTokenLabClient().generate_json("sys", "hello")
    assert exc_down.value.category == "provider_unavailable"

    # 2. Start Rust service with 64KB body limit; test wrong token (401) and oversized body (413)
    proc, rust_url = _start_rust(binary, rust_port, mock_port, token, max_body=65536)
    try:
        bad_transport = RustInferenceTransport(base_url=rust_url, auth_token="wrong-token")
        with pytest.raises(ModelGatewayError) as exc_auth:
            bad_transport.generate_json(
                InferenceRequest(provider="amd", model="DeepSeek-V4.1-Flash", messages=({"role": "user", "content": "hi"},), request_id="bad-auth")
            )
        assert exc_auth.value.category == "authentication_failed"
        assert "wrong-token" not in str(exc_auth.value)
        bad_transport.close()

        # Oversized body rejected with 413 Payload Too Large
        big = httpx.post(
            f"{rust_url}/v1/generate_json",
            headers={"X-Atlas-Internal-Token": token, "Content-Type": "application/json"},
            content=('{"pad":"' + ("x" * 70000) + '"}').encode(),
            timeout=5.0,
        )
        assert big.status_code == 413

        # 3. Crash Rust service (SIGKILL) -> clean provider_unavailable; restart -> immediate recovery!
        proc.kill()
        proc.wait(timeout=5)
        with pytest.raises(ModelGatewayError) as exc_crash:
            AMDTokenLabClient().generate_json("sys", "after crash")
        assert exc_crash.value.category == "provider_unavailable"

        proc, _ = _start_rust(binary, rust_port, mock_port, token)
        recovered = AMDTokenLabClient().generate_json("sys", "after restart")
        assert "SELECT region" in recovered["sql"]
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock_srv.shutdown()
        mock_srv.server_close()


def test_security_internal_token_not_in_frontend_bundle():
    dist = ROOT / "frontend" / "dist"
    if not dist.is_dir():
        pytest.skip("frontend/dist not built")
    for p in dist.rglob("*.js"):
        txt = p.read_text(encoding="utf-8", errors="ignore")
        assert "ATLAS_INFERENCE_TOKEN" not in txt
        assert "X-Atlas-Internal-Token" not in txt
