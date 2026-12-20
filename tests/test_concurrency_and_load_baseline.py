"""Phase 2 & Phase 5: Concurrent Execution, Isolation, Cancellation & Failure/Stress Tests.

Uses isolated synthetic SQLite databases and deterministic mock providers (no production DBs,
no uncontrolled paid API calls). Designed to run against the current Python/FastAPI baseline
and be reusable against a future Rust inference runtime.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent.cancellation import CancelledGeneration, cancellation_scope, check_cancelled
from agent.gemini_qwen_pipeline import (
    AMDTokenLabClient,
    AtlasPipeline,
    GeminiClient,
    ModelGatewayError,
    QwenClient,
)
from agent.runtime.execution_budget import BudgetExceeded, ExecutionBudget, active_budget
from connectors.sqlalchemy_connector import SQLAlchemyConnector


def _make_synthetic_db(path: Path, *, seed_offset: int = 0) -> SQLAlchemyConnector:
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute(
        "CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL, units INTEGER)"
    )
    rows = [
        (1 + seed_offset, "North", 1000.0 + seed_offset * 10, 10),
        (2 + seed_offset, "South", 2000.0 + seed_offset * 10, 20),
        (3 + seed_offset, "East", 1500.0 + seed_offset * 10, 15),
        (4 + seed_offset, "West", 2500.0 + seed_offset * 10, 25),
    ]
    cur.executemany("INSERT INTO sales VALUES (?, ?, ?, ?)", rows)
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
    )


class _DeterministicMockSQLProvider:
    """Thread-safe mock SQL provider with configurable latency, failure modes, and concurrency tracking."""

    def __init__(
        self,
        *,
        provider: str = "amd",
        model: str = "DeepSeek-V4.1-Flash",
        delay_s: float = 0.03,
        fail_exc: Exception | None = None,
        return_malformed: bool = False,
    ):
        self.provider = provider
        self.model = model
        self.delay_s = delay_s
        self.fail_exc = fail_exc
        self.return_malformed = return_malformed
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0
        self.calls = 0

    def generate_json(self, system: str, user: str) -> dict:
        check_cancelled()
        with self._lock:
            self.calls += 1
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
        try:
            # Poll cancellation during simulated latency
            end = time.monotonic() + self.delay_s
            while time.monotonic() < end:
                check_cancelled()
                time.sleep(min(0.005, max(0.0, end - time.monotonic())))
            if self.fail_exc is not None:
                raise self.fail_exc
            if self.return_malformed:
                raise ModelGatewayError(
                    "Malformed JSON from provider",
                    provider=self.provider,
                    model=self.model,
                    category="malformed_response",
                )
            # Extract target database_id and region filter hint from user payload if present
            import re as _re
            m_db = _re.search(r'"(db_[A-Za-z0-9_]+)"', user)
            db_id = m_db.group(1) if m_db else "db_sales"
            region = None
            for candidate in ("North", "South", "East", "West"):
                if candidate.lower() in user.lower():
                    region = candidate
                    break
            sql = (
                f"SELECT region, SUM(amount) AS total_amount FROM sales WHERE region = '{region}' GROUP BY region"
                if region
                else "SELECT region, SUM(amount) AS total_amount FROM sales GROUP BY region ORDER BY total_amount DESC"
            )
            return {
                "database_id": db_id,
                "sql": sql,
                "explanation": f"Aggregated sales for {region or 'all regions'}",
            }
        finally:
            with self._lock:
                self.active -= 1


class _DeterministicMockQwen:
    """Thread-safe mock Qwen interpreter with concurrency tracking."""

    def __init__(self, *, delay_s: float = 0.02, fail_exc: Exception | None = None):
        self.model = "qwen2.5:7b"
        self.delay_s = delay_s
        self.fail_exc = fail_exc
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0
        self.calls = 0

    def generate_json(self, system: str, user: str) -> dict:
        check_cancelled()
        with self._lock:
            self.calls += 1
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
        try:
            end = time.monotonic() + self.delay_s
            while time.monotonic() < end:
                check_cancelled()
                time.sleep(min(0.005, max(0.0, end - time.monotonic())))
            if self.fail_exc is not None:
                raise self.fail_exc
            return {
                "answer": "Sales totals computed successfully.",
                "description": "Deterministic mock interpretation.",
                "visualization": {"recommended": False},
            }
        finally:
            with self._lock:
                self.active -= 1


def _build_schema_snapshot(connector: SQLAlchemyConnector) -> dict:
    db_id = connector.connection_id
    return {
        "sql": {
            "databases": {
                db_id: {
                    "dialect": "sqlite",
                    "database_name": connector.database_name,
                    "tables": {
                        "sales": {
                            "columns": {
                                "id": {"type": "INTEGER", "primary_key": True},
                                "region": {"type": "TEXT"},
                                "amount": {"type": "REAL"},
                                "units": {"type": "INTEGER"},
                            },
                            "row_count": 4,
                        }
                    },
                    "relationships": [],
                }
            }
        },
        "excel": {},
    }


def _run_pipeline_request(
    connector: SQLAlchemyConnector,
    sql_provider: Any,
    qwen: Any,
    question: str,
    *,
    owner: str,
    scope: str,
    cancel_event: threading.Event | None = None,
    timeout_s: float | None = None,
) -> tuple[Any, dict, dict]:
    schema = _build_schema_snapshot(connector)
    pipeline = AtlasPipeline(
        {connector.connection_id: connector},
        {},
        qwen=qwen,
        gemini=sql_provider,
        provider=getattr(sql_provider, "provider", "amd"),
    )
    budget = ExecutionBudget.configured()
    budget.timeout_seconds = timeout_s
    token = active_budget.set(budget)
    ev = cancel_event or threading.Event()
    try:
        with cancellation_scope(ev):
            return pipeline.run(
                question,
                schema,
                owner=owner,
                scope=scope,
                sql_generation_schema=schema,
                schema_resolution_mode="in_memory_snapshot",
            )
    finally:
        active_budget.reset(token)


# ---------------------------------------------------------------------------
# Phase 2: User & Datasource Isolation
# ---------------------------------------------------------------------------

def test_concurrent_user_and_datasource_isolation(tmp_path: Path):
    """Two users querying different datasources simultaneously never leak SQL or results."""
    db_a = _make_synthetic_db(tmp_path / "user_a.db", seed_offset=0)
    db_b = _make_synthetic_db(tmp_path / "user_b.db", seed_offset=100)
    sql_prov = _DeterministicMockSQLProvider(delay_s=0.04)
    qwen = _DeterministicMockQwen(delay_s=0.02)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_a = pool.submit(
                _run_pipeline_request, db_a, sql_prov, qwen, "Show North sales", owner="1", scope="chat_1"
            )
            f_b = pool.submit(
                _run_pipeline_request, db_b, sql_prov, qwen, "Show South sales", owner="2", scope="chat_2"
            )
            _, res_a, _ = f_a.result(timeout=10)
            _, res_b, _ = f_b.result(timeout=10)

        assert res_a["rows"] == [{"region": "North", "total_amount": 1000.0}]
        assert res_b["rows"] == [{"region": "South", "total_amount": 3000.0}]
        assert "North" in res_a["sql"] and "South" not in res_a["sql"]
        assert "South" in res_b["sql"] and "North" not in res_b["sql"]
        assert sql_prov.peak_active >= 2, "Independent user requests must overlap in execution"
    finally:
        db_a.close()
        db_b.close()


# ---------------------------------------------------------------------------
# Phase 2: Parallel Execution at Concurrency 2, 5, 10, 20
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("concurrency", [2, 5, 10, 20])
def test_parallel_execution_overlaps(tmp_path: Path, concurrency: int):
    """Verify 2, 5, 10, and 20 simultaneous independent requests overlap instead of serializing."""
    db = _make_synthetic_db(tmp_path / f"par_{concurrency}.db")
    sql_prov = _DeterministicMockSQLProvider(delay_s=0.10)
    qwen = _DeterministicMockQwen(delay_s=0.03)
    regions = ["North", "South", "East", "West"]

    try:
        started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [
                pool.submit(
                    _run_pipeline_request,
                    db,
                    sql_prov,
                    qwen,
                    f"Show {regions[i % 4]} sales",
                    owner=str(i + 1),
                    scope=f"chat_{i + 1}",
                )
                for i in range(concurrency)
            ]
            results = [f.result(timeout=20) for f in futures]
        wall_s = time.perf_counter() - started

        assert len(results) == concurrency
        for i, (_, res, _) in enumerate(results):
            assert not res.get("error")
            assert res["rows"][0]["region"] == regions[i % 4]
        # Overlap check: concurrent peak >= 2 and wall time strictly below serialized sum
        assert sql_prov.peak_active >= min(concurrency, 2)
        assert wall_s < concurrency * 0.13
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Phase 2: Provider Concurrency & Failure Isolation
# ---------------------------------------------------------------------------

def test_provider_concurrency_and_isolated_failure(tmp_path: Path):
    """AMD and Gemini + Qwen run concurrently; one provider failing does not affect others."""
    db = _make_synthetic_db(tmp_path / "providers.db")
    amd_ok = _DeterministicMockSQLProvider(provider="amd", delay_s=0.04)
    gemini_fail = _DeterministicMockSQLProvider(
        provider="gemini",
        delay_s=0.02,
        fail_exc=ModelGatewayError("Invalid API key", provider="gemini", model="gemini-2.5-flash", category="authentication", status_code=401),
    )
    qwen = _DeterministicMockQwen(delay_s=0.02)

    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_amd_1 = pool.submit(_run_pipeline_request, db, amd_ok, qwen, "Show North sales", owner="1", scope="c1")
            f_amd_2 = pool.submit(_run_pipeline_request, db, amd_ok, qwen, "Show East sales", owner="2", scope="c2")
            f_gem = pool.submit(_run_pipeline_request, db, gemini_fail, qwen, "Show South sales", owner="3", scope="c3")

            _, res_1, _ = f_amd_1.result(timeout=10)
            _, res_2, _ = f_amd_2.result(timeout=10)
            _, res_gem, _ = f_gem.result(timeout=10)

        assert res_1["rows"] == [{"region": "North", "total_amount": 1000.0}]
        assert res_2["rows"] == [{"region": "East", "total_amount": 1500.0}]
        assert res_gem.get("error"), "Failing provider must return an error result"
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Phase 2: Targeted Cancellation Isolation
# ---------------------------------------------------------------------------

def test_targeted_cancellation_does_not_affect_sibling_requests(tmp_path: Path):
    """Cancelling one request aborts only that request; sibling requests complete cleanly."""
    db = _make_synthetic_db(tmp_path / "cancel.db")
    sql_prov = _DeterministicMockSQLProvider(delay_s=0.25)
    qwen = _DeterministicMockQwen(delay_s=0.02)
    cancel_a = threading.Event()
    cancel_b = threading.Event()

    def _trigger_cancel():
        time.sleep(0.05)
        cancel_a.set()

    try:
        threading.Thread(target=_trigger_cancel, daemon=True).start()
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_a = pool.submit(
                _run_pipeline_request, db, sql_prov, qwen, "Show North sales", owner="1", scope="c1", cancel_event=cancel_a
            )
            f_b = pool.submit(
                _run_pipeline_request, db, sql_prov, qwen, "Show South sales", owner="2", scope="c2", cancel_event=cancel_b
            )
            with pytest.raises(CancelledGeneration):
                f_a.result(timeout=10)
            _, res_b, _ = f_b.result(timeout=10)

        assert res_b["rows"] == [{"region": "South", "total_amount": 2000.0}]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Phase 5: Failure & Stress Matrix (Timeout, Auth, Network, Malformed JSON, Deadline)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "category,exc",
    [
        ("timeout", ModelGatewayError("Request timed out", provider="amd", model="DeepSeek-V4.1-Flash", category="timeout")),
        ("authentication", ModelGatewayError("401 Unauthorized", provider="amd", model="DeepSeek-V4.1-Flash", category="authentication", status_code=401)),
        ("network_failure", ModelGatewayError("Connection reset", provider="amd", model="DeepSeek-V4.1-Flash", category="network_failure")),
        ("malformed_response", ModelGatewayError("Invalid JSON", provider="amd", model="DeepSeek-V4.1-Flash", category="malformed_response")),
    ],
)
def test_failure_modes_isolated_and_non_crashing(tmp_path: Path, category: str, exc: Exception):
    db = _make_synthetic_db(tmp_path / f"fail_{category}.db")
    bad_prov = _DeterministicMockSQLProvider(delay_s=0.01, fail_exc=exc)
    qwen = _DeterministicMockQwen(delay_s=0.01)
    try:
        _, res, _ = _run_pipeline_request(db, bad_prov, qwen, "Show North sales", owner="1", scope="c1")
        assert res.get("error"), f"Failure mode {category} must report error, never silent success"
        assert res.get("rows") == []
    finally:
        db.close()
