"""Phase 8 Benchmark & Real-Provider Validation Harness: Python Transport vs Rust Inference Engine.

Compares identical workloads across concurrency levels 1, 2, 5, 10, 20 against a local
deterministic mock HTTP upstream server (so network jitter does not distort transport comparison),
plus measures in-flight cancellation latency and optionally runs 1 minimal smoke call per
configured real provider (`--real-providers`).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import threading
import time

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.cancellation import CancelledGeneration, cancellation_scope
from agent.gemini_qwen_pipeline import AMDTokenLabClient, GeminiClient, QwenClient
from agent.inference.rust_transport import RustInferenceTransport
from agent.runtime.execution_budget import ExecutionBudget, active_budget


def _percentile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(math.ceil((p / 100.0) * len(s))) - 1))
    return s[idx]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _BenchUpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        if "SLOW_CANCEL_3S" in raw:
            time.sleep(3.0)
        elif self.path == "/v1/chat/completions":
            time.sleep(0.03)
        elif self.path == "/api/chat":
            time.sleep(0.02)

        if self.path == "/v1/chat/completions":
            payload = {
                "choices": [{"message": {"content": '{"sql":"SELECT 1","database_id":"b"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 20, "total_tokens": 110},
            }
        else:
            payload = {
                "message": {"content": '{"answer":"ok","description":"","visualization":{}}'},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 40,
                "eval_count": 12,
                "total_duration": 20_000_000,
                "eval_duration": 10_000_000,
            }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def run_transport_comparison(levels: tuple[int, ...] = (1, 2, 5, 10, 20), iterations_per_worker: int = 3) -> dict:
    binary = ROOT / "rust_inference_engine/target/release/atlas-inference-engine.exe"
    if not binary.is_file():
        binary = ROOT / "rust_inference_engine/target/debug/atlas-inference-engine.exe"
    if not binary.is_file():
        raise FileNotFoundError("Build rust_inference_engine first")

    mock_port = _free_port()
    rust_port = _free_port()
    token = "bench-internal-token"
    mock_srv = ThreadingHTTPServer(("127.0.0.1", mock_port), _BenchUpstreamHandler)
    threading.Thread(target=mock_srv.serve_forever, daemon=True).start()

    env = os.environ.copy()
    env.update({
        "ATLAS_INFERENCE_HOST": "127.0.0.1",
        "ATLAS_INFERENCE_PORT": str(rust_port),
        "ATLAS_INFERENCE_TOKEN": token,
        "AMD_API_KEY": "bench-key",
        "AMD_BASE_URL": f"http://127.0.0.1:{mock_port}/v1",
        "AMD_MODEL": "DeepSeek-V4.1-Flash",
        "OLLAMA_HOST": f"http://127.0.0.1:{mock_port}",
        "QWEN_MODEL": "qwen3.5:27b",
        "ATLAS_AMD_CONCURRENCY": "20",
        "ATLAS_QWEN_CONCURRENCY": "20",
        "RUST_LOG": "error",
    })
    rust_proc = subprocess.Popen([str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    rust_url = f"http://127.0.0.1:{rust_port}"

    for _ in range(60):
        try:
            if httpx.get(f"{rust_url}/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    py_proc = psutil.Process(os.getpid())
    rs_proc = psutil.Process(rust_proc.pid)

    def _bench_mode(mode: str) -> dict:
        os.environ["ATLAS_INFERENCE_TRANSPORT"] = mode
        os.environ["ATLAS_INFERENCE_URL"] = rust_url
        os.environ["ATLAS_INFERENCE_TOKEN"] = token
        amd = AMDTokenLabClient(api_key="bench-key", base_url=f"http://127.0.0.1:{mock_port}/v1", model="DeepSeek-V4.1-Flash")
        qwen = QwenClient(host=f"http://127.0.0.1:{mock_port}", model="qwen3.5:27b")

        # Warm-up
        amd.generate_json("sys", "warm")
        qwen.generate_json("sys", "warm")

        mode_levels = []
        for conc in levels:
            total_reqs = conc * iterations_per_worker
            latencies: list[float] = []
            errors = 0
            lock = threading.Lock()
            t_wall = time.perf_counter()

            def _task(idx: int):
                nonlocal errors
                for _ in range(iterations_per_worker):
                    t0 = time.perf_counter()
                    budget = ExecutionBudget.configured()
                    tok = active_budget.set(budget)
                    try:
                        amd.generate_json("sys", f"req-{idx}")
                        qwen.generate_json("sys", f"interp-{idx}")
                        ms = (time.perf_counter() - t0) * 1000.0
                        with lock:
                            latencies.append(ms)
                    except Exception:
                        with lock:
                            errors += 1
                    finally:
                        active_budget.reset(tok)

            with ThreadPoolExecutor(max_workers=conc) as pool:
                futs = [pool.submit(_task, i) for i in range(conc)]
                for f in futs:
                    f.result(timeout=60)
            wall_s = time.perf_counter() - t_wall
            succeeded = len(latencies)
            # Simulated upstream = 30ms AMD + 20ms Qwen = 50ms per pair
            avg_ms = sum(latencies) / max(1, succeeded)
            mode_levels.append({
                "concurrency": conc,
                "samples": total_reqs,
                "succeeded": succeeded,
                "errors": errors,
                "wall_seconds": round(wall_s, 4),
                "requests_per_minute": round((succeeded / wall_s) * 60.0, 2) if wall_s > 0 else 0.0,
                "avg_latency_ms": round(avg_ms, 2),
                "p50_latency_ms": round(_percentile(latencies, 50), 2),
                "p95_latency_ms": round(_percentile(latencies, 95), 2),
                "p99_latency_ms": round(_percentile(latencies, 99), 2),
                "estimated_transport_overhead_ms": round(max(0.0, avg_ms - 50.0), 2),
                "python_rss_mb": round(py_proc.memory_info().rss / 1048576, 2),
                "rust_rss_mb": round(rs_proc.memory_info().rss / 1048576, 2),
            })

        # Measure real in-flight cancellation latency on a 3s slow upstream request
        cancel_ev = threading.Event()
        cancel_triggered_at = 0.0

        def _fire_cancel():
            nonlocal cancel_triggered_at
            time.sleep(0.10)
            cancel_triggered_at = time.perf_counter()
            cancel_ev.set()

        threading.Thread(target=_fire_cancel, daemon=True).start()
        cancelled_in_flight = False
        cancel_latency_ms = 0.0
        with cancellation_scope(cancel_ev):
            try:
                amd.generate_json("sys", "SLOW_CANCEL_3S")
                cancel_latency_ms = round((time.perf_counter() - cancel_triggered_at) * 1000.0, 2)
            except CancelledGeneration:
                cancelled_in_flight = True
                cancel_latency_ms = round((time.perf_counter() - cancel_triggered_at) * 1000.0, 2)

        return {
            "transport": mode,
            "in_flight_cancel_aborted": cancelled_in_flight,
            "in_flight_cancel_latency_ms": cancel_latency_ms,
            "levels": mode_levels,
        }

    try:
        py_res = _bench_mode("python")
        rs_res = _bench_mode("rust")
        return {
            "environment": {
                "python": platform.python_version(),
                "os": platform.platform(),
                "cpu_count": os.cpu_count(),
                "rust_binary": str(binary.relative_to(ROOT)),
                "simulated_upstream_pair_ms": 50.0,
            },
            "python_transport": py_res,
            "rust_transport": rs_res,
        }
    finally:
        rust_proc.terminate()
        try:
            rust_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            rust_proc.kill()
        mock_srv.shutdown()
        mock_srv.server_close()


def run_real_provider_smoke(*, only: str | None = None) -> dict:
    """Run 1 minimal bounded call per real configured provider via the live Rust engine."""
    binary = ROOT / "rust_inference_engine/target/release/atlas-inference-engine.exe"
    if not binary.is_file():
        binary = ROOT / "rust_inference_engine/target/debug/atlas-inference-engine.exe"
    rust_port = _free_port()
    token = "real-smoke-token"
    env = os.environ.copy()
    env.update({
        "ATLAS_INFERENCE_HOST": "127.0.0.1",
        "ATLAS_INFERENCE_PORT": str(rust_port),
        "ATLAS_INFERENCE_TOKEN": token,
        "RUST_LOG": "warn",
    })
    proc = subprocess.Popen([str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    rust_url = f"http://127.0.0.1:{rust_port}"
    for _ in range(60):
        try:
            if httpx.get(f"{rust_url}/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    os.environ["ATLAS_INFERENCE_TRANSPORT"] = "rust"
    os.environ["ATLAS_INFERENCE_URL"] = rust_url
    os.environ["ATLAS_INFERENCE_TOKEN"] = token

    report: dict[str, dict] = {}
    try:
        from agent.inference.contracts import InferenceRequest
        transport = RustInferenceTransport(base_url=rust_url, auth_token=token)
        report["readiness"] = transport.ready()

        # 1. AMD Token Lab (JSON + Streaming + Token Usage)
        if only in (None, "amd"):
            t0 = time.perf_counter()
            try:
                amd_req = InferenceRequest(
                    provider="amd",
                    model=os.getenv("AMD_MODEL", "DeepSeek-V4.1-Flash"),
                    messages=(
                        {"role": "system", "content": 'Return ONLY valid JSON: {"ok": true, "engine": "amd"}'},
                        {"role": "user", "content": 'Reply with {"ok": true, "engine": "amd"}'},
                    ),
                    request_id="real-amd-json",
                    correlation_id="real-amd-json",
                    read_timeout_s=30.0,
                    max_tokens=64,
                )
                amd_resp = transport.generate_json(amd_req)
                s_t0 = time.perf_counter()
                chunks = list(transport.stream(InferenceRequest(
                    provider="amd",
                    model=os.getenv("AMD_MODEL", "DeepSeek-V4.1-Flash"),
                    messages=({"role": "user", "content": "Say OK in 2 words."},),
                    request_id="real-amd-stream",
                    correlation_id="real-amd-stream",
                    stream=True,
                    read_timeout_s=30.0,
                    max_tokens=32,
                )))
                report["amd"] = {
                    "ok": True,
                    "model": amd_resp.model,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "provider_latency_ms": round(amd_resp.telemetry.provider_latency_ms, 2),
                    "parsed_json": amd_resp.parsed_json,
                    "usage": {
                        "prompt_tokens": amd_resp.usage.prompt_tokens,
                        "completion_tokens": amd_resp.usage.completion_tokens,
                        "total_tokens": amd_resp.usage.total_tokens,
                    },
                    "stream_ok": bool(chunks) and chunks[-1].done,
                    "stream_chunks": len(chunks),
                    "stream_text": "".join(c.delta for c in chunks)[:80],
                    "stream_wall_ms": round((time.perf_counter() - s_t0) * 1000, 2),
                }
            except Exception as exc:
                report["amd"] = {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 2), "error_type": type(exc).__name__, "category": getattr(exc, "category", None)}

        # 2. Google Gemini (verified model JSON + Streaming + usageMetadata)
        if only in (None, "gemini"):
            t0 = time.perf_counter()
            try:
                import config as _cfg
                gem_model = _cfg.GEMINI_PRIMARY_MODEL or _cfg.GEMINI_MODEL or "gemini-3-flash-preview"
                gem_resp = transport.generate_json(InferenceRequest(
                    provider="gemini",
                    model=gem_model,
                    messages=(
                        {"role": "system", "content": 'Return ONLY valid JSON: {"ok": true, "engine": "gemini"}'},
                        {"role": "user", "content": 'Reply with {"ok": true, "engine": "gemini"}'},
                    ),
                    request_id="real-gem-json",
                    correlation_id="real-gem-json",
                    read_timeout_s=30.0,
                    max_tokens=256,
                    max_retries=0,
                ))
                s_t0 = time.perf_counter()
                g_chunks = list(transport.stream(InferenceRequest(
                    provider="gemini",
                    model=gem_model,
                    messages=({"role": "user", "content": "Say OK in 2 words."},),
                    request_id="real-gem-stream",
                    correlation_id="real-gem-stream",
                    stream=True,
                    response_format="text",
                    read_timeout_s=30.0,
                    max_tokens=128,
                    max_retries=0,
                )))
                report["gemini"] = {
                    "ok": True,
                    "model": gem_resp.model,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "provider_latency_ms": round(gem_resp.telemetry.provider_latency_ms, 2),
                    "parsed_json": gem_resp.parsed_json,
                    "usage": {
                        "prompt_tokens": gem_resp.usage.prompt_tokens,
                        "completion_tokens": gem_resp.usage.completion_tokens,
                        "total_tokens": gem_resp.usage.total_tokens,
                    },
                    "stream_ok": bool(g_chunks) and g_chunks[-1].done,
                    "stream_chunks": len(g_chunks),
                    "stream_text": "".join(c.delta for c in g_chunks)[:80],
                    "stream_wall_ms": round((time.perf_counter() - s_t0) * 1000, 2),
                }
            except Exception as exc:
                report["gemini"] = {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 2), "error_type": type(exc).__name__, "category": getattr(exc, "category", None)}

        # 3. Ollama / Qwen (JSON + Streaming + token usage)
        if only in (None, "qwen"):
            t0 = time.perf_counter()
            try:
                qwen_model = os.getenv("QWEN_MODEL", "qwen3.5:27b")
                qwen_resp = transport.generate_json(InferenceRequest(
                    provider="qwen",
                    model=qwen_model,
                    messages=(
                        {"role": "system", "content": 'Return ONLY valid JSON: {"answer": "ok", "description": "test"}'},
                        {"role": "user", "content": 'Reply with {"answer": "ok", "description": "test"}'},
                    ),
                    request_id="real-qwen-json",
                    correlation_id="real-qwen-json",
                    read_timeout_s=45.0,
                    max_tokens=128,
                ), num_ctx=2048)
                s_t0 = time.perf_counter()
                q_chunks = list(transport.stream(InferenceRequest(
                    provider="qwen",
                    model=qwen_model,
                    messages=({"role": "user", "content": "Say OK in 2 words."},),
                    request_id="real-qwen-stream",
                    correlation_id="real-qwen-stream",
                    stream=True,
                    response_format="text",
                    read_timeout_s=45.0,
                    max_tokens=32,
                )))
                report["qwen"] = {
                    "ok": True,
                    "model": qwen_resp.model,
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                    "provider_latency_ms": round(qwen_resp.telemetry.provider_latency_ms, 2),
                    "parsed_json": qwen_resp.parsed_json,
                    "usage": {
                        "prompt_tokens": qwen_resp.usage.prompt_tokens,
                        "completion_tokens": qwen_resp.usage.completion_tokens,
                        "total_tokens": qwen_resp.usage.total_tokens,
                    },
                    "stream_ok": bool(q_chunks) and q_chunks[-1].done,
                    "stream_chunks": len(q_chunks),
                    "stream_text": "".join(c.delta for c in q_chunks)[:80],
                    "stream_wall_ms": round((time.perf_counter() - s_t0) * 1000, 2),
                }
            except Exception as exc:
                report["qwen"] = {"ok": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 2), "error_type": type(exc).__name__, "category": getattr(exc, "category", None)}

        transport.close()
        return report
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    out_dir = ROOT / "benchmarks"
    out_dir.mkdir(exist_ok=True)
    if "--real-providers" in sys.argv:
        only_arg = None
        for i, a in enumerate(sys.argv):
            if a == "--only" and i + 1 < len(sys.argv):
                only_arg = sys.argv[i + 1].strip().lower()
        res = run_real_provider_smoke(only=only_arg)
        fp = out_dir / "real_provider_rust_smoke.json"
        if only_arg and fp.is_file():
            merged = json.loads(fp.read_text(encoding="utf-8"))
            merged.update(res)
            res = merged
        fp.write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(json.dumps(res, indent=2))
    else:
        res = run_transport_comparison()
        (out_dir / "python_vs_rust_transport_benchmark.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        print(json.dumps(res, indent=2))
