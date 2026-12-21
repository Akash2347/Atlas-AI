"""Atlas AI — Repeatable Concurrency & Performance Benchmark Harness (Python Baseline + Rust Adapter Interface).

Measures concurrency levels 1, 2, 5, 10, and 20 against isolated synthetic SQLite data and
deterministic mock providers (with configurable simulated provider latency so Atlas Python
overhead is cleanly separated from provider wait time).

Usage:
    .\\.venv\\Scripts\\python.exe scripts/benchmark_concurrency_baseline.py
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
import threading
import time
from typing import Protocol

import psutil

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.cancellation import CancelledGeneration, cancellation_scope, check_cancelled
from agent.gemini_qwen_pipeline import AtlasPipeline
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from connectors.sqlalchemy_connector import SQLAlchemyConnector


class InferenceBenchmarkAdapter(Protocol):
    """Reusable adapter interface so Python baseline and future Rust runtime run identical benchmarks."""

    name: str

    def run_once(self, question: str, *, owner: str, scope: str, cancel_event: threading.Event | None = None) -> dict: ...


@dataclass
class ConcurrencyLevelResult:
    adapter: str
    concurrency: int
    total_requests: int
    succeeded: int
    failed: int
    timed_out: int
    error_rate: float
    wall_seconds: float
    requests_per_minute: float
    avg_latency_ms: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    avg_provider_wait_ms: float
    avg_atlas_overhead_ms: float
    avg_sql_exec_ms: float
    avg_qwen_interp_ms: float
    peak_active_requests: int
    schema_reflection_calls: int
    schema_cache_hits: int
    schema_singleflight_waits: int
    cpu_percent: float
    memory_rss_mb: float


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil((p / 100.0) * len(ordered))) - 1))
    return ordered[idx]


class _BenchmarkSQLProvider:
    def __init__(self, delay_s: float = 0.04):
        self.provider = "amd"
        self.model = "DeepSeek-V4.1-Flash"
        self.delay_s = delay_s
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0

    def generate_json(self, system: str, user: str) -> dict:
        check_cancelled()
        with self._lock:
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
        t0 = time.perf_counter()
        try:
            end = time.monotonic() + self.delay_s
            while time.monotonic() < end:
                check_cancelled()
                time.sleep(min(0.005, max(0.0, end - time.monotonic())))
            budget = active_budget.get()
            if budget is not None:
                budget.provider_wait_seconds += time.perf_counter() - t0
                budget.provider_calls += 1
            return {
                "database_id": "bench_db",
                "sql": "SELECT region, SUM(amount) AS total_amount FROM sales GROUP BY region ORDER BY total_amount DESC",
                "explanation": "Regional sales totals",
            }
        finally:
            with self._lock:
                self.active -= 1


class _BenchmarkQwenProvider:
    def __init__(self, delay_s: float = 0.03):
        self.model = "qwen2.5:7b"
        self.delay_s = delay_s

    def generate_json(self, system: str, user: str) -> dict:
        check_cancelled()
        t0 = time.perf_counter()
        end = time.monotonic() + self.delay_s
        while time.monotonic() < end:
            check_cancelled()
            time.sleep(min(0.005, max(0.0, end - time.monotonic())))
        budget = active_budget.get()
        if budget is not None:
            budget.provider_wait_seconds += time.perf_counter() - t0
            budget.provider_calls += 1
        return {
            "answer": "Regional sales totals computed.",
            "description": "Benchmark interpretation.",
            "visualization": {"recommended": False},
        }


class PythonPipelineAdapter:
    """Baseline adapter executing AtlasPipeline directly in Python against a shared connector."""

    name = "python_fastapi_baseline"

    def __init__(self, db_path: Path, *, sql_delay_s: float = 0.04, qwen_delay_s: float = 0.03, disable_schema_cache: bool = False):
        self.db_path = db_path
        self.disable_schema_cache = disable_schema_cache
        self.connector = SQLAlchemyConnector("", None, "", "", database=str(db_path), connection_id="bench_db", dialect="sqlite")
        if disable_schema_cache:
            # Force full reflection on every execution for true before-cache baseline comparison
            self.connector.get_schema_fingerprint = lambda: None  # type: ignore[method-assign]
        self.sql_provider = _BenchmarkSQLProvider(delay_s=sql_delay_s)
        self.qwen_provider = _BenchmarkQwenProvider(delay_s=qwen_delay_s)
        self.schema = {
            "sql": {
                "databases": {
                    "bench_db": {
                        "dialect": "sqlite",
                        "database_name": str(db_path),
                        "tables": {
                            "sales": {
                                "columns": {
                                    "id": {"type": "INTEGER", "primary_key": True},
                                    "region": {"type": "TEXT"},
                                    "amount": {"type": "REAL"},
                                    "units": {"type": "INTEGER"},
                                },
                                "row_count": 200,
                            }
                        },
                        "relationships": [],
                    }
                }
            },
            "excel": {},
        }

    def close(self) -> None:
        self.connector.close()

    def run_once(self, question: str, *, owner: str, scope: str, cancel_event: threading.Event | None = None) -> dict:
        pipeline = AtlasPipeline(
            {self.connector.connection_id: self.connector},
            {},
            qwen=self.qwen_provider,
            gemini=self.sql_provider,
            provider="amd",
        )
        budget = ExecutionBudget.configured()
        token = active_budget.set(budget)
        ev = cancel_event or threading.Event()
        started = time.perf_counter()
        try:
            with cancellation_scope(ev):
                _, res, timing = pipeline.run(
                    question,
                    self.schema,
                    owner=owner,
                    scope=scope,
                    sql_generation_schema=self.schema,
                    schema_resolution_mode="in_memory_snapshot",
                )
            total_ms = (time.perf_counter() - started) * 1000.0
            provider_ms = budget.provider_wait_seconds * 1000.0
            return {
                "ok": not bool(res.get("error")),
                "total_ms": total_ms,
                "provider_wait_ms": provider_ms,
                "atlas_overhead_ms": max(0.0, total_ms - provider_ms),
                "sql_exec_ms": float(budget.stages.get("sql_execution", 0.0)) * 1000.0,
                "qwen_interp_ms": float(budget.stages.get("result_interpretation", 0.0)) * 1000.0,
                "stages": dict(budget.stages),
            }
        finally:
            active_budget.reset(token)


def _create_bench_db(path: Path) -> Path:
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE sales (id INTEGER PRIMARY KEY, region TEXT, amount REAL, units INTEGER)")
    regions = ("North", "South", "East", "West")
    cur.executemany(
        "INSERT INTO sales VALUES (?, ?, ?, ?)",
        [(i, regions[i % 4], float((i % 50) * 100 + 250), (i % 10) + 1) for i in range(1, 201)],
    )
    conn.commit()
    conn.close()
    return path


def run_benchmark(levels: tuple[int, ...] = (1, 2, 5, 10, 20), *, disable_schema_cache: bool = False) -> dict:
    from metadata.schema_metadata_cache import get_schema_metadata_cache
    schema_cache = get_schema_metadata_cache()
    proc = psutil.Process(os.getpid())
    bench_tmp = ROOT / "benchmarks" / ".tmp_bench"
    bench_tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=bench_tmp, ignore_cleanup_errors=True) as tmp:
        db_path = _create_bench_db(Path(tmp) / "bench.db")
        adapter = PythonPipelineAdapter(db_path, disable_schema_cache=disable_schema_cache)
        try:
            results: list[dict] = []
            for conc in levels:
                schema_cache.invalidate()
                schema_cache.reset_stats()
                adapter.sql_provider.peak_active = 0
                proc.cpu_percent(interval=None)
                wall_start = time.perf_counter()
                records: list[dict] = []
                failed = 0
                with ThreadPoolExecutor(max_workers=conc) as pool:
                    futures = [
                        pool.submit(
                            adapter.run_once,
                            f"Show regional sales totals (req {i})",
                            owner=str(i + 1),
                            scope=f"bench_{conc}_{i}",
                        )
                        for i in range(conc)
                    ]
                    for fut in futures:
                        try:
                            rec = fut.result(timeout=30)
                            records.append(rec)
                            if not rec["ok"]:
                                failed += 1
                        except Exception:
                            failed += 1
                wall_s = time.perf_counter() - wall_start
                cpu_pct = proc.cpu_percent(interval=None)
                rss_mb = proc.memory_info().rss / (1024 * 1024)
                cache_stats = schema_cache.stats()
                totals = [r["total_ms"] for r in records]
                succeeded = len(records) - failed
                level_res = ConcurrencyLevelResult(
                    adapter=adapter.name + ("_no_cache" if disable_schema_cache else "_with_schema_cache"),
                    concurrency=conc,
                    total_requests=conc,
                    succeeded=succeeded,
                    failed=failed,
                    timed_out=0,
                    error_rate=round(failed / conc, 4),
                    wall_seconds=round(wall_s, 4),
                    requests_per_minute=round((succeeded / wall_s) * 60.0, 2) if wall_s > 0 else 0.0,
                    avg_latency_ms=round(sum(totals) / len(totals), 2) if totals else 0.0,
                    p50_latency_ms=round(_percentile(totals, 50), 2),
                    p95_latency_ms=round(_percentile(totals, 95), 2),
                    p99_latency_ms=round(_percentile(totals, 99), 2),
                    avg_provider_wait_ms=round(sum(r["provider_wait_ms"] for r in records) / len(records), 2) if records else 0.0,
                    avg_atlas_overhead_ms=round(sum(r["atlas_overhead_ms"] for r in records) / len(records), 2) if records else 0.0,
                    avg_sql_exec_ms=round(sum(r["sql_exec_ms"] for r in records) / len(records), 2) if records else 0.0,
                    avg_qwen_interp_ms=round(sum(r["qwen_interp_ms"] for r in records) / len(records), 2) if records else 0.0,
                    peak_active_requests=adapter.sql_provider.peak_active,
                    schema_reflection_calls=cache_stats["reflections"],
                    schema_cache_hits=cache_stats["hits"],
                    schema_singleflight_waits=cache_stats["singleflight_waits"],
                    cpu_percent=round(cpu_pct, 2),
                    memory_rss_mb=round(rss_mb, 2),
                )
                results.append(asdict(level_res))

            # Cancellation latency benchmark
            cancel_ev = threading.Event()
            cancel_started = 0.0

            def _cancel_soon():
                nonlocal cancel_started
                time.sleep(0.015)
                cancel_started = time.perf_counter()
                cancel_ev.set()

            threading.Thread(target=_cancel_soon, daemon=True).start()
            cancel_ms = 0.0
            cancel_propagated = False
            try:
                cancel_res = adapter.run_once("Cancel me", owner="99", scope="cancel_bench", cancel_event=cancel_ev)
                cancel_ms = round((time.perf_counter() - cancel_started) * 1000.0, 2) if cancel_started else 0.0
                cancel_propagated = not cancel_res["ok"]
            except CancelledGeneration:
                cancel_ms = round((time.perf_counter() - cancel_started) * 1000.0, 2)
                cancel_propagated = True

            return {
                "environment": {
                    "python": platform.python_version(),
                    "os": platform.platform(),
                    "cpu_count": os.cpu_count(),
                    "rust_runtime_available": False,
                    "schema_cache_enabled": not disable_schema_cache,
                    "mode": "mock_providers_isolated_sqlite",
                    "simulated_sql_provider_ms": 40.0,
                    "simulated_qwen_provider_ms": 30.0,
                },
                "cancellation_completion_ms": cancel_ms,
                "cancellation_propagated_cleanly": cancel_propagated,
                "levels": results,
            }
        finally:
            adapter.close()


def run_sustained_benchmark(*, duration_seconds: float = 3.0, concurrency: int = 5, independent_datasources: bool = False) -> dict:
    """Run a sustained-load benchmark with meaningful sample sizes for p50/p95/p99."""
    from metadata.schema_metadata_cache import get_schema_metadata_cache
    schema_cache = get_schema_metadata_cache()
    schema_cache.invalidate()
    schema_cache.reset_stats()
    proc = psutil.Process(os.getpid())
    bench_tmp = ROOT / "benchmarks" / ".tmp_bench"
    bench_tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=bench_tmp, ignore_cleanup_errors=True) as tmp:
        adapters: list[PythonPipelineAdapter] = []
        if independent_datasources:
            for i in range(concurrency):
                p = _create_bench_db(Path(tmp) / f"sustained_{i}.db")
                adapters.append(PythonPipelineAdapter(p))
        else:
            p = _create_bench_db(Path(tmp) / "sustained_shared.db")
            adapters.append(PythonPipelineAdapter(p))
        try:
            # Warm cache once before steady-state sustained timing
            for ad in adapters:
                ad.run_once("warmup", owner="0", scope="warmup")
            schema_cache.reset_stats()
            rss_start = proc.memory_info().rss / (1024 * 1024)
            proc.cpu_percent(interval=None)
            started = time.perf_counter()
            stop_at = time.monotonic() + max(0.5, duration_seconds)
            records: list[dict] = []
            failed = 0
            rec_lock = threading.Lock()

            def _worker(idx: int):
                nonlocal failed
                ad = adapters[idx % len(adapters)]
                n = 0
                while time.monotonic() < stop_at:
                    n += 1
                    try:
                        rec = ad.run_once(f"Show regional sales ({idx}-{n})", owner=str(idx + 1), scope=f"sus_{idx}_{n}")
                        with rec_lock:
                            records.append(rec)
                            if not rec["ok"]:
                                failed += 1
                    except Exception:
                        with rec_lock:
                            failed += 1

            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futs = [pool.submit(_worker, i) for i in range(concurrency)]
                for f in futs:
                    f.result(timeout=duration_seconds + 30)

            wall_s = time.perf_counter() - started
            cpu_pct = proc.cpu_percent(interval=None)
            rss_end = proc.memory_info().rss / (1024 * 1024)
            st = schema_cache.stats()
            totals = [r["total_ms"] for r in records]
            succeeded = len(records) - failed
            return {
                "workload": "sustained_independent_datasources" if independent_datasources else "sustained_shared_datasource",
                "concurrency": concurrency,
                "duration_seconds": round(wall_s, 3),
                "sample_count": len(records),
                "succeeded": succeeded,
                "failed": failed,
                "error_rate": round(failed / max(1, len(records)), 4),
                "requests_per_minute": round((succeeded / wall_s) * 60.0, 2) if wall_s > 0 else 0.0,
                "avg_latency_ms": round(sum(totals) / len(totals), 2) if totals else 0.0,
                "p50_latency_ms": round(_percentile(totals, 50), 2),
                "p95_latency_ms": round(_percentile(totals, 95), 2),
                "p99_latency_ms": round(_percentile(totals, 99), 2),
                "avg_provider_wait_ms": round(sum(r["provider_wait_ms"] for r in records) / len(records), 2) if records else 0.0,
                "avg_atlas_overhead_ms": round(sum(r["atlas_overhead_ms"] for r in records) / len(records), 2) if records else 0.0,
                "avg_sql_exec_ms": round(sum(r["sql_exec_ms"] for r in records) / len(records), 2) if records else 0.0,
                "schema_reflections": st["reflections"],
                "schema_cache_hits": st["hits"],
                "cache_hit_rate": round(st["hits"] / max(1, st["hits"] + st["reflections"]), 4),
                "cpu_percent": round(cpu_pct, 2),
                "memory_rss_start_mb": round(rss_start, 2),
                "memory_rss_end_mb": round(rss_end, 2),
                "memory_growth_mb": round(rss_end - rss_start, 2),
            }
        finally:
            for ad in adapters:
                ad.close()


if __name__ == "__main__":
    if "--live-provider" in sys.argv and "--confirm-live-api" not in sys.argv:
        raise SystemExit("Refusing to run live provider benchmark without explicit --confirm-live-api flag.")
    if "--sustained" in sys.argv:
        dur = 3.0
        conc = 5
        indep = "--independent-datasources" in sys.argv
        for i, a in enumerate(sys.argv):
            if a == "--duration" and i + 1 < len(sys.argv):
                dur = float(sys.argv[i + 1])
            if a == "--concurrency" and i + 1 < len(sys.argv):
                conc = int(sys.argv[i + 1])
        payload = run_sustained_benchmark(duration_seconds=dur, concurrency=conc, independent_datasources=indep)
        out_dir = ROOT / "benchmarks"
        out_dir.mkdir(exist_ok=True)
        fname = "sustained_independent_results.json" if indep else "sustained_shared_results.json"
        (out_dir / fname).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        raise SystemExit(0)

    no_cache = "--no-schema-cache" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    payload = run_benchmark(disable_schema_cache=no_cache)
    out_dir = ROOT / "benchmarks"
    out_dir.mkdir(exist_ok=True)
    out_name = args[0] if args else ("schema_cache_disabled_results.json" if no_cache else "schema_cache_enabled_results.json")
    out_path = out_dir / out_name
    out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
