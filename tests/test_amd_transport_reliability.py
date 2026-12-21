"""Regression tests for AMD / Rust inference transport reliability."""
from __future__ import annotations

import http.server
import json
import logging
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from agent.gemini_qwen_pipeline import ModelGatewayError
from agent.inference.contracts import InferenceRequest
from agent.inference.rust_transport import RustInferenceTransport

ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = ROOT / "rust_inference_engine" / "target" / "release" / (
    "atlas-inference-engine.exe" if os.name == "nt" else "atlas-inference-engine"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_rust_transport_remote_protocol_error_logs_sanitized_and_is_non_retryable(caplog):
    """RemoteProtocolError must not duplicate upstream LLM calls and must never leak tokens."""
    secret_token = "atlas-secret-token-xyz-99999"
    transport = RustInferenceTransport(base_url="http://127.0.0.1:8790", auth_token=secret_token)
    req = InferenceRequest(
        provider="amd",
        model="DeepSeek-V4.1-Flash",
        messages=({"role": "user", "content": "SELECT 1"},),
        request_id="req-proto-1",
        correlation_id="corr-proto-1",
    )
    with patch.object(
        transport._client,
        "post",
        side_effect=httpx.RemoteProtocolError(f"Server disconnected without sending a response ({secret_token})"),
    ):
        with caplog.at_level(logging.ERROR, logger="atlas.inference.rust_transport"):
            with pytest.raises(ModelGatewayError) as exc_info:
                transport.generate_json(req)

    err = exc_info.value
    assert err.category == "transport_error"
    assert err.provider_code == "RUST_REMOTE_PROTOCOL_ERROR"
    assert err.retryable is False
    assert any("corr-proto-1" in r.message and "remote_protocol_error" in r.message for r in caplog.records)
    assert all(secret_token not in r.message for r in caplog.records)
    transport.close()


@pytest.mark.skipif(not RUST_BIN.is_file(), reason="Release Rust inference binary not built")
def test_rust_engine_survives_closed_stdout_pipe_without_dropping_amd_response():
    """Closing stdout/stderr pipes (detached parent) must never panic in tracing and drop HTTP responses."""
    mock_port = _free_port()
    rust_port = _free_port()

    class _MockAmdHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            body = json.dumps({
                "id": "mock-amd-1",
                "model": "DeepSeek-V4.1-Flash",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": json.dumps({"sql": "SELECT 1 AS ok"})},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    mock_server = http.server.ThreadingHTTPServer(("127.0.0.1", mock_port), _MockAmdHandler)
    mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
    mock_thread.start()

    env = os.environ.copy()
    env["ATLAS_INFERENCE_HOST"] = "127.0.0.1"
    env["ATLAS_INFERENCE_PORT"] = str(rust_port)
    env["ATLAS_INFERENCE_TOKEN"] = "test-closed-pipe-token-12345"
    env["AMD_BASE_URL"] = f"http://127.0.0.1:{mock_port}/v1"
    env["AMD_API_KEY"] = "test-amd-key-12345"
    env["AMD_MODEL"] = "DeepSeek-V4.1-Flash"

    proc = subprocess.Popen(
        [str(RUST_BIN)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        # Wait until /health responds
        deadline = time.monotonic() + 8.0
        ready = False
        with httpx.Client(timeout=2.0) as c:
            while time.monotonic() < deadline:
                try:
                    if c.get(f"http://127.0.0.1:{rust_port}/health").status_code == 200:
                        ready = True
                        break
                except Exception:
                    time.sleep(0.1)
        assert ready, "Rust inference engine failed to start"

        # Simulate parent process closing stdout/stderr pipes
        assert proc.stdout is not None and proc.stderr is not None
        proc.stdout.close()
        proc.stderr.close()

        transport = RustInferenceTransport(
            base_url=f"http://127.0.0.1:{rust_port}",
            auth_token="test-closed-pipe-token-12345",
        )
        try:
            for idx in range(2):
                resp = transport.generate_json(
                    InferenceRequest(
                        provider="amd",
                        model="DeepSeek-V4.1-Flash",
                        messages=({"role": "user", "content": f"Query {idx}"},),
                        request_id=f"closed-pipe-req-{idx}",
                        correlation_id=f"closed-pipe-corr-{idx}",
                        max_retries=0,
                    )
                )
                assert resp.parsed_json == {"sql": "SELECT 1 AS ok"}
                assert resp.usage.total_tokens == 18
        finally:
            transport.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        mock_server.shutdown()
        mock_server.server_close()
