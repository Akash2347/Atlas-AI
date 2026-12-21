"""Phase 2, 3, 4, 5, 6 & 8 Verification Suite — Pre-Rust Hardening Tests.

Tests:
- Same-user multi-chat parallel execution & isolation (backend)
- Datasource connection pool exhaustion, acquisition timeout, independent pools,
  failure cleanup, cancellation while waiting, and reconnection
- Per-provider concurrency gates (independent providers never serialize each other),
  slot-wait cancellation, retry-backoff cancellation, no retry on 401, token telemetry
- Versioned Rust-ready Inference Contract v1.0.0
- Sustained-load execution (sample count, cache hit rate, zero errors, bounded memory)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.error import HTTPError

import psutil
import pytest

from agent.cancellation import CancelledGeneration, cancellation_scope
from agent.gemini_qwen_pipeline import (
    AMDTokenLabClient,
    AtlasPipeline,
    GeminiClient,
    ModelGatewayError,
    _post_json,
)
from agent.inference.contracts import (
    CONTRACT_VERSION,
    NORMALIZED_ERROR_CATEGORIES,
    InferenceRequest,
    InferenceResponse,
    ProviderConcurrencyGates,
    TokenUsage,
)
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from connectors.sqlalchemy_connector import (
    DatasourcePoolConfig,
    PoolExhaustedError,
    SQLAlchemyConnector,
)
from metadata.schema_metadata_cache import get_schema_metadata_cache


def _make_db(path: Path, *, pool_config: DatasourcePoolConfig | None = None) -> SQLAlchemyConnector:
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL)")
    cur.executemany(
        "INSERT INTO sales VALUES (?, ?, ?)",
        [(1, "North", 100.0), (2, "South", 200.0), (3, "East", 150.0), (4, "West", 250.0)],
    )
    conn.commit()
    conn.close()
    return SQLAlchemyConnector(
        "",
        None,
        "",
        "",
        database=str(path),
        connection_id=f"db_{path.stem}",
        dialect="sqlite",
        pool_config=pool_config,
    )


# ---------------------------------------------------------------------------
# Phase 2: Same-User Multi-Chat Parallelism (Backend)
# ---------------------------------------------------------------------------

def test_same_user_two_chats_execute_in_parallel_with_isolated_agents(tmp_path: Path, monkeypatch):
    """One user sending two simultaneous requests to two different chats must overlap,
    not serialize on ws.lock, and never cross-contaminate chat state or callbacks.
    """
    import web_api.server as server

    user = {"id": 9901, "name": "MultiChat", "email": "mc@example.com", "role": "admin"}
    ws = server.Workspace(authorization_context=str(user["id"]))
    db = _make_db(tmp_path / "same_user_mc.db")
    ws.connectors[db.connection_id] = db

    active_lock = threading.Lock()
    active_count = 0
    peak_active = 0
    callbacks_seen: dict[str, list[str]] = {}

    class _OverlappingAgent:
        def __init__(self, tag: str):
            self.tag = tag
            self.activity_callback = None

        def ask(self, question, history, **kwargs):
            nonlocal active_count, peak_active
            with active_lock:
                active_count += 1
                peak_active = max(peak_active, active_count)
            try:
                if self.activity_callback:
                    self.activity_callback("pipeline", "running", f"chat:{kwargs.get('chat_id')}")
                time.sleep(0.12)
                from agent.schemas import ChatResponse
                return ChatResponse(answer=f"Answer for {question}"), {
                    "rows": [{"q": question}],
                    "columns": ["q"],
                    "row_count": 1,
                    "answer": f"Answer for {question}",
                }, {"total_seconds": 0.12}
            finally:
                with active_lock:
                    active_count -= 1

    # Verify per-chat locks on the same Workspace do NOT block different chat IDs
    lock_a = ws.chat_lock(101)
    lock_b = ws.chat_lock(202)
    assert lock_a is not lock_b

    def _run_chat(chat_id: int, question: str):
        with ws.chat_lock(chat_id):
            ag = _OverlappingAgent(f"req_{chat_id}")
            events: list[str] = []
            ag.activity_callback = lambda c, p, d: events.append(d)
            _, res, _ = ag.ask(question, [], chat_id=chat_id)
            callbacks_seen[str(chat_id)] = events
            return res

    try:
        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(_run_chat, 101, "North")
            fb = pool.submit(_run_chat, 202, "South")
            res_a = fa.result(timeout=5)
            res_b = fb.result(timeout=5)
        elapsed = time.perf_counter() - t0

        assert peak_active == 2, "Same user's two different chats must overlap in execution"
        assert elapsed < 0.22, f"Expected parallel execution (<0.22s), took {elapsed:.3f}s"
        assert res_a["answer"] == "Answer for North"
        assert res_b["answer"] == "Answer for South"
        assert callbacks_seen["101"] == ["chat:101"]
        assert callbacks_seen["202"] == ["chat:202"]

        # Verify isolated_agent_for_request creates distinct DataAgent instances per call
        a1 = server.isolated_agent_for_request(ws)
        a2 = server.isolated_agent_for_request(ws)
        assert a1 is not a2
        assert a1.pipeline is not a2.pipeline
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Phase 3: Datasource Connection Pool Management
# ---------------------------------------------------------------------------

def test_pool_exhaustion_timeout_cleanup_cancellation_and_isolation(tmp_path: Path):
    cfg_tight = DatasourcePoolConfig(pool_size=1, max_overflow=0, pool_timeout=0.15, pool_recycle=300, max_queued=1)
    db_a = _make_db(tmp_path / "pool_a.db", pool_config=cfg_tight)
    db_b = _make_db(tmp_path / "pool_b.db", pool_config=cfg_tight)

    try:
        # 1. Pool exhaustion + queue limit rejection + timeout
        holder_acquired = threading.Event()
        release_holder = threading.Event()

        def _hold_slot():
            with db_a._pool_gate.checkout():
                holder_acquired.set()
                release_holder.wait(timeout=5)

        t_hold = threading.Thread(target=_hold_slot, daemon=True)
        t_hold.start()
        assert holder_acquired.wait(timeout=2)

        # Independent datasource B is NOT blocked by exhausted datasource A!
        t0 = time.perf_counter()
        res_b = db_b.execute_select("SELECT COUNT(*) AS c FROM sales")
        assert res_b["rows"][0]["c"] == 4
        assert time.perf_counter() - t0 < 0.5

        # Waiter 1 enters bounded queue and cancels cleanly before timeout
        cancel_ev = threading.Event()

        def _cancelled_waiter():
            with cancellation_scope(cancel_ev):
                with db_a._pool_gate.checkout():
                    pass

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_cancel = pool.submit(_cancelled_waiter)
            time.sleep(0.03)
            # While waiter 1 occupies the single queue slot (max_queued=1), waiter 2 is rejected fast!
            with pytest.raises(PoolExhaustedError, match="queue is full"):
                with db_a._pool_gate.checkout():
                    pass
            cancel_ev.set()
            with pytest.raises(CancelledGeneration):
                f_cancel.result(timeout=2)

        # Waiter 3 times out cleanly on pool_timeout without leaking credentials
        with pytest.raises(PoolExhaustedError, match="Timed out waiting"):
            with db_a._pool_gate.checkout():
                pass

        release_holder.set()
        t_hold.join(timeout=2)

        # 2. Cleanup after exception releases slot immediately
        try:
            with db_a._pool_gate.checkout():
                raise RuntimeError("boom during query")
        except RuntimeError:
            pass
        st = db_a.pool_stats()
        assert st["active"] == 0 and st["queued"] == 0
        assert st["timeouts"] >= 1 and st["rejections"] >= 1

        # 3. Normal query succeeds after recovery
        ok_res = db_a.execute_select("SELECT region FROM sales ORDER BY id")
        assert len(ok_res["rows"]) == 4
    finally:
        db_a.close()
        db_b.close()


# ---------------------------------------------------------------------------
# Phase 4 & 8: Provider Concurrency Gates, Cancellation, Telemetry & Contract
# ---------------------------------------------------------------------------

def test_per_provider_gates_isolate_providers_and_support_slot_cancellation():
    gates = ProviderConcurrencyGates({"amd": 1, "qwen": 2})
    amd_held = threading.Event()
    release_amd = threading.Event()

    def _hold_amd():
        with gates.acquire("amd"):
            amd_held.set()
            release_amd.wait(timeout=5)

    t = threading.Thread(target=_hold_amd, daemon=True)
    t.start()
    assert amd_held.wait(timeout=2)

    try:
        # Qwen slot acquires immediately without waiting for AMD!
        t0 = time.perf_counter()
        with gates.acquire("qwen"):
            pass
        assert time.perf_counter() - t0 < 0.2

        # Cancelled request waiting on AMD slot aborts cleanly
        cancel_ev = threading.Event()

        def _wait_amd():
            with cancellation_scope(cancel_ev):
                with gates.acquire("amd"):
                    pass

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(_wait_amd)
            time.sleep(0.04)
            cancel_ev.set()
            with pytest.raises(CancelledGeneration):
                fut.result(timeout=2)
    finally:
        release_amd.set()
        t.join(timeout=2)

    assert gates.stats()["amd"]["active"] == 0


def test_post_json_never_retries_401_and_cancels_during_retry_backoff(monkeypatch):
    import agent.gemini_qwen_pipeline as pipeline_mod

    # 1. 401 auth error must NOT be retried (exactly 1 attempt)
    attempts = 0

    def _raise_401(req, timeout=None):
        nonlocal attempts
        attempts += 1
        raise HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad key"}}'))

    monkeypatch.setattr(pipeline_mod, "urlopen", _raise_401)
    with pytest.raises(ModelGatewayError) as exc_info:
        _post_json("https://example.invalid/v1/chat/completions", {}, {}, 5.0, provider="amd", model="DeepSeek-V4.1-Flash", max_retries=2)
    assert attempts == 1
    assert exc_info.value.category == "authentication"

    # 2. Transient 503 retry backoff is interrupted immediately on cancellation
    cancel_ev = threading.Event()
    retry_attempts = 0

    def _raise_503(req, timeout=None):
        nonlocal retry_attempts
        retry_attempts += 1
        threading.Timer(0.05, cancel_ev.set).start()
        raise HTTPError(req.full_url, 503, "Unavailable", {"Retry-After": "5"}, io.BytesIO(b'{}'))

    monkeypatch.setattr(pipeline_mod, "urlopen", _raise_503)
    t0 = time.perf_counter()
    with cancellation_scope(cancel_ev):
        with pytest.raises(CancelledGeneration):
            _post_json("https://example.invalid/v1/chat/completions", {}, {}, 5.0, provider="amd", model="DeepSeek-V4.1-Flash", max_retries=2)
    assert retry_attempts == 1
    assert time.perf_counter() - t0 < 0.5


def test_token_usage_recorded_for_amd_and_gemini_without_fabrication(monkeypatch):
    import agent.gemini_qwen_pipeline as pipeline_mod

    # AMD with real usage
    budget = ExecutionBudget.configured()
    tok = active_budget.set(budget)
    try:
        monkeypatch.setattr(
            pipeline_mod,
            "_post_json",
            lambda *a, **kw: {
                "choices": [{"message": {"content": '{"sql": "SELECT 1", "database_id": "d1"}'}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 45},
            },
        )
        amd = AMDTokenLabClient(api_key="test-key", model="DeepSeek-V4.1-Flash")
        amd.generate_json("sys", "usr")
        assert budget.prompt_tokens == 120
        assert budget.completion_tokens == 45
        assert budget.token_usage_available is True

        # Gemini with usageMetadata
        monkeypatch.setattr(
            pipeline_mod,
            "_post_json",
            lambda *a, **kw: {
                "candidates": [{"content": {"parts": [{"text": '{"sql": "SELECT 1"}'}]}}],
                "usageMetadata": {"promptTokenCount": 80, "candidatesTokenCount": 30},
            },
        )
        gem = GeminiClient(api_key="test-key", model="gemini-2.5-flash")
        gem.generate_json("sys", "usr")
        assert budget.prompt_tokens == 200
        assert budget.completion_tokens == 75
    finally:
        active_budget.reset(tok)


def test_rust_ready_inference_contract_types():
    assert CONTRACT_VERSION == "1.0.0"
    assert "authentication" in NORMALIZED_ERROR_CATEGORIES
    assert "cancelled" in NORMALIZED_ERROR_CATEGORIES
    req = InferenceRequest(
        provider="amd",
        model="DeepSeek-V4.1-Flash",
        messages=({"role": "user", "content": "hi"},),
        request_id="req-1",
        correlation_id="corr-1",
    )
    resp = InferenceResponse(
        provider="amd",
        model="DeepSeek-V4.1-Flash",
        content='{"ok": true}',
        parsed_json={"ok": True},
        usage=TokenUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        request_id="req-1",
        correlation_id="corr-1",
    )
    assert req.contract_version == "1.0.0"
    assert resp.usage.total_tokens == 15


# ---------------------------------------------------------------------------
# Phase 6: Sustained Load Test
# ---------------------------------------------------------------------------

def test_sustained_load_zero_errors_high_cache_hit_rate_bounded_memory(tmp_path: Path):
    """Run sustained multi-user concurrent workload for 1.5s and verify stability."""
    db = _make_db(tmp_path / "sustained.db")
    cache = get_schema_metadata_cache()
    cache.invalidate()
    cache.reset_stats()

    class _FastSQL:
        provider = "amd"
        model = "DeepSeek-V4.1-Flash"
        def generate_json(self, system, user):
            time.sleep(0.01)
            return {"database_id": db.connection_id, "sql": "SELECT region, SUM(amount) AS t FROM sales GROUP BY region"}

    class _FastQwen:
        model = "qwen-test"
        def generate_json(self, system, user):
            time.sleep(0.005)
            return {"answer": "Total by region computed.", "description": "", "visualization": {"recommended": False}}

    schema = {
        "sql": {
            "databases": {
                db.connection_id: {
                    "dialect": "sqlite",
                    "database_name": db.database_name,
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

    proc = psutil.Process(os.getpid())
    rss_start = proc.memory_info().rss / (1024 * 1024)
    stop_at = time.monotonic() + 1.5
    completed = 0
    errors = 0
    count_lock = threading.Lock()

    def _worker(worker_id: int):
        nonlocal completed, errors
        pipe = AtlasPipeline({db.connection_id: db}, {}, qwen=_FastQwen(), gemini=_FastSQL(), provider="amd")
        while time.monotonic() < stop_at:
            budget = ExecutionBudget.configured()
            tok = active_budget.set(budget)
            try:
                _, res, _ = pipe.run(
                    "Show sales by region",
                    schema,
                    owner=str(worker_id),
                    scope=f"sustained_{worker_id}",
                    sql_generation_schema=schema,
                    schema_resolution_mode="in_memory_snapshot",
                )
                with count_lock:
                    if res.get("error"):
                        errors += 1
                    else:
                        completed += 1
            except Exception:
                with count_lock:
                    errors += 1
            finally:
                active_budget.reset(tok)

    try:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futs = [pool.submit(_worker, i) for i in range(5)]
            for f in futs:
                f.result(timeout=15)

        rss_end = proc.memory_info().rss / (1024 * 1024)
        st = cache.stats()
        assert completed >= 20, f"Expected >=20 sustained completions, got {completed}"
        assert errors == 0, f"Expected 0 errors under sustained load, got {errors}"
        assert st["reflections"] <= 2, f"Expected <=2 reflections via cache, got {st['reflections']}"
        assert st["hits"] >= completed - 5
        assert (rss_end - rss_start) < 64.0, f"Unexpected RSS growth: {rss_end - rss_start:.2f} MB"
    finally:
        db.close()
