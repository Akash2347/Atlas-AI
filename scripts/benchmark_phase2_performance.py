"""Atlas AI — Phase 2 End-to-End Performance & Concurrency Benchmark Suite.

Preserves Phase 1 artifacts (`benchmarks/perf_baseline_before.json`, `benchmarks/perf_baseline_after.json`)
and writes Phase 2 measurements to `benchmarks/perf_phase2_after.json`.

Measures separately:
  1. Cold schema introspection per dialect (MSSQL RealEstateDB, PostgreSQL atlas_ai, MySQL status):
     - Brand-new connector cold connect + batched vs legacy SQLAlchemy reflection
     - Warm-pool cold-cache batched vs legacy reflection
     - Full inspect_sql_database() cold (incl. before+after fingerprint) vs warm
     - Zero-diff structural equivalence assertion
  2. ResultStore.materialize() sub-stage breakdown (2,000 rows x 15 cols):
     - True wall latency without tracemalloc AND apples-to-apples latency + peak MB with tracemalloc
     - Sub-stage timings: _result_profile, row json.dumps, meta json.dumps (+ size kB), sqlite write, page1 cold/warm
  3. Frontend bundle & deferred chart-loading verification (index.html preloads + static import check).
  4. Expanded concurrency, cache stress & memory benchmarks at 10, 25, and 50 concurrent mixed requests:
     - Multi-user ResultStore materialize + page reads + LRU eviction (>128 entries) + owner isolation
     - Live RealEstateDB 5-widget Dashboard hydration + Dashboard Intelligence
     - SQL verification + analytical guard
     - Concurrent schema requests (single-flight + warm cache hits)
     - Reports p50 / p95 / p99, throughput (req/s), error count, and RSS memory profile.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import tracemalloc
from typing import Any

from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from agent.dashboard.intelligence import DashboardIntelligenceService
from agent.dashboard.orchestrator import DashboardOrchestrator
from agent.dashboard.sql_guard import validate_analytical_sql
from agent.gemini_qwen_pipeline import SQLQuery, SQLVerifier
from agent.runtime.result_store import ResultStore, ResultUnavailable, _result_profile
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from memory.dashboard_store import DashboardStore
from metadata.schema_inspector import compact_schema, inspect_sql_database, invalidate_cached_sql_schema
from metadata.schema_metadata_cache import get_schema_metadata_cache


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def _rss_mb() -> float:
    try:
        import psutil
        return round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
    except Exception:
        return 0.0


def _diff_schemas(legacy: dict[str, Any], batched: dict[str, Any]) -> list[str]:
    diffs: list[str] = []
    lt, bt = legacy["tables"], batched["tables"]
    if set(lt) != set(bt):
        diffs.append(f"tables_mismatch:{set(lt) ^ set(bt)}")
    for tbl in sorted(set(lt) & set(bt)):
        l_e, b_e = lt[tbl], bt[tbl]
        if l_e.get("schema") != b_e.get("schema"):
            diffs.append(f"{tbl}:schema")
        if l_e.get("description") != b_e.get("description"):
            diffs.append(f"{tbl}:description")
        if l_e.get("unique_constraints_status") != b_e.get("unique_constraints_status"):
            diffs.append(f"{tbl}:uc_status")
        l_ucs = sorted(tuple(u["column_names"]) for u in (l_e.get("unique_constraints") or []))
        b_ucs = sorted(tuple(u["column_names"]) for u in (b_e.get("unique_constraints") or []))
        if l_ucs != b_ucs:
            diffs.append(f"{tbl}:ucs")
        lc, bc = l_e["columns"], b_e["columns"]
        if list(lc) != list(bc):
            diffs.append(f"{tbl}:columns")
        for col in set(lc) & set(bc):
            for field in ("nullable", "primary_key", "description"):
                if lc[col].get(field) != bc[col].get(field):
                    diffs.append(f"{tbl}.{col}.{field}")
    l_rels = sorted((r["from_table"], tuple(r["from_columns"]), r["to_table"], tuple(r["to_columns"])) for r in legacy["relationships"])
    b_rels = sorted((r["from_table"], tuple(r["from_columns"]), r["to_table"], tuple(r["to_columns"])) for r in batched["relationships"])
    if l_rels != b_rels:
        diffs.append(f"relationships_mismatch:{len(l_rels)}vs{len(b_rels)}")
    return diffs


def _bench_dialect_introspection(build_fn, label: str) -> tuple[dict[str, Any], dict[str, Any]]:
    # 1. Brand-new connector cold batched (includes initial DB driver handshake)
    c_batched = build_fn()
    try:
        invalidate_cached_sql_schema()
        t0 = time.perf_counter()
        b_meta = c_batched.get_schema_metadata()
        cold_connect_batched_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        # Warm-pool batched get_schema_metadata (3 runs -> p50)
        warm_pool_batched = []
        for _ in range(3):
            tw = time.perf_counter()
            _ = c_batched.get_schema_metadata()
            warm_pool_batched.append((time.perf_counter() - tw) * 1000.0)

        # Full cold inspect_sql_database (before + batched reflect + after fingerprint)
        invalidate_cached_sql_schema()
        tf = time.perf_counter()
        raw_full = inspect_sql_database(c_batched)
        cold_inspect_sql_database_ms = round((time.perf_counter() - tf) * 1000.0, 2)

        # Warm inspect_sql_database (fingerprint cache hit)
        warm_hits = []
        for _ in range(5):
            th = time.perf_counter()
            _ = inspect_sql_database(c_batched)
            warm_hits.append((time.perf_counter() - th) * 1000.0)
    finally:
        c_batched.close()

    # 2. Brand-new connector cold legacy SQLAlchemy reflection
    c_legacy = build_fn()
    try:
        t0 = time.perf_counter()
        l_meta = c_legacy._get_schema_metadata_legacy()
        cold_connect_legacy_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        # Warm-pool legacy reflection
        t1 = time.perf_counter()
        _ = c_legacy._get_schema_metadata_legacy()
        warm_pool_legacy_ms = round((time.perf_counter() - t1) * 1000.0, 2)
    finally:
        c_legacy.close()

    diffs = _diff_schemas(l_meta, b_meta)
    assert not diffs, f"{label} schema diff detected: {diffs}"
    comp = compact_schema(raw_full)

    return {
        "status": "measured_live",
        "label": label,
        "tables": len(b_meta["tables"]),
        "relationships": len(b_meta["relationships"]),
        "compact_schema_json_kb": round(len(json.dumps(comp, default=str).encode("utf-8")) / 1024.0, 2),
        "cold_connect_legacy_ms": cold_connect_legacy_ms,
        "cold_connect_batched_ms": cold_connect_batched_ms,
        "cold_connect_speedup_x": round(cold_connect_legacy_ms / max(0.01, cold_connect_batched_ms), 2),
        "warm_pool_legacy_ms": warm_pool_legacy_ms,
        "warm_pool_batched_p50_ms": _pct(warm_pool_batched, 50),
        "warm_pool_speedup_x": round(warm_pool_legacy_ms / max(0.01, _pct(warm_pool_batched, 50)), 2),
        "cold_inspect_sql_database_ms": cold_inspect_sql_database_ms,
        "warm_inspect_sql_database_p50_ms": _pct(warm_hits, 50),
        "equivalence_diffs": len(diffs),
    }, comp


def _bench_result_store_phase2() -> dict[str, Any]:
    cols = ["project_name", "city_name", "booking_status", "booking_month", "tower_name"] + [f"metric_{i}" for i in range(10)]
    rows = [
        {
            "project_name": f"Project_{r % 25}",
            "city_name": f"City_{r % 8}",
            "booking_status": "Active" if r % 10 else "Cancelled",
            "booking_month": f"2024-{(r % 12) + 1:02d}-01",
            "tower_name": f"Tower_{r % 15}",
            **{f"metric_{i}": float((r + 1) * (i + 1) * 100.5) for i in range(10)},
        }
        for r in range(2000)
    ]

    # Sub-stage profiling without tracemalloc
    t0 = time.perf_counter()
    prof = _result_profile(rows, cols)
    t_prof = round((time.perf_counter() - t0) * 1000.0, 2)

    t0 = time.perf_counter()
    ser_rows = [(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")),) for row in rows]
    t_row_json = round((time.perf_counter() - t0) * 1000.0, 2)

    t0 = time.perf_counter()
    meta_json = json.dumps({"profile": prof}, ensure_ascii=False, separators=(",", ":"))
    t_meta_json = round((time.perf_counter() - t0) * 1000.0, 2)

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "substage.sqlite3"
        t0 = time.perf_counter()
        conn = sqlite3.connect(p)
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = MEMORY")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("CREATE TABLE result_rows (sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        conn.execute("CREATE TABLE metadata (payload TEXT NOT NULL)")
        conn.executemany("INSERT INTO result_rows(payload) VALUES (?)", ser_rows)
        conn.execute("INSERT INTO metadata VALUES (?)", (meta_json,))
        conn.commit()
        conn.close()
        t_sqlite = round((time.perf_counter() - t0) * 1000.0, 2)

        store = ResultStore(td)
        # True latency WITHOUT tracemalloc (5 runs -> p50)
        mat_times = []
        last_rid = ""
        for i in range(5):
            tm = time.perf_counter()
            snap = store.materialize([{"columns": cols, "rows": rows}], owner="1", scope=f"p2_{i}")
            mat_times.append((time.perf_counter() - tm) * 1000.0)
            last_rid = snap["result_id"]

        # Separate tracemalloc measurement (apples-to-apples with Phase 1)
        tracemalloc.start()
        tm_s = time.perf_counter()
        _ = store.materialize([{"columns": cols, "rows": rows}], owner="1", scope="p2_tm")
        mat_with_tracemalloc_ms = round((time.perf_counter() - tm_s) * 1000.0, 2)
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        # Cold disk page read (after clearing page cache)
        with store._page_cache_lock:
            store._page_cache.clear()
        tc = time.perf_counter()
        _ = store.page(last_rid, "1", page=1)
        page1_cold_disk_ms = round((time.perf_counter() - tc) * 1000.0, 3)

        # Warm page reads (20x)
        warm_times = []
        for _ in range(20):
            tw = time.perf_counter()
            _ = store.page(last_rid, "1", page=1)
            warm_times.append((time.perf_counter() - tw) * 1000.0)

    return {
        "rows": 2000,
        "columns": 15,
        "profile_groups_kept": sorted(prof["groups"].keys()),
        "meta_json_kb": round(len(meta_json.encode("utf-8")) / 1024.0, 2),
        "substage_ms": {
            "_result_profile": t_prof,
            "row_json_dumps_2000": t_row_json,
            "meta_json_dumps": t_meta_json,
            "sqlite_ddl_insert_commit": t_sqlite,
        },
        "materialize_no_tracemalloc_p50_ms": _pct(mat_times, 50),
        "materialize_no_tracemalloc_p95_ms": _pct(mat_times, 95),
        "materialize_with_tracemalloc_ms": mat_with_tracemalloc_ms,
        "peak_alloc_mb": round(peak_bytes / (1024 * 1024), 2),
        "page1_cold_disk_ms": page1_cold_disk_ms,
        "page1_warm_p50_ms": _pct(warm_times, 50),
        "page1_warm_p95_ms": _pct(warm_times, 95),
    }


def _bench_frontend_bundle_phase2() -> dict[str, Any]:
    dist_dir = ROOT / "frontend/dist"
    assets_dir = dist_dir / "assets"
    index_html_path = dist_dir / "index.html"
    if not assets_dir.is_dir() or not index_html_path.is_file():
        return {"built": False}

    index_html = index_html_path.read_text(encoding="utf-8")
    eager_assets = re.findall(r'href="/assets/([^"]+\.js)"|src="/assets/([^"]+\.js)"', index_html)
    eager_names = [a or b for a, b in eager_assets]

    js_files = {p.name: p for p in assets_dir.glob("*.js")}
    eager_raw = 0
    eager_gz = 0
    eager_detail = []
    for name in eager_names:
        p = js_files.get(name)
        if not p:
            continue
        raw = p.stat().st_size
        gz = len(gzip.compress(p.read_bytes(), compresslevel=6))
        eager_raw += raw
        eager_gz += gz
        eager_detail.append({"name": name, "kb": round(raw / 1024.0, 2), "gzip_kb": round(gz / 1024.0, 2)})

    entry_file = next((p for n, p in js_files.items() if n.startswith("index-")), None)
    entry_src = entry_file.read_text(encoding="utf-8") if entry_file else ""
    static_recharts_imports = re.findall(r'import[^;]*vendor-recharts[^;]*;', entry_src)

    recharts_file = next((p for n, p in js_files.items() if n.startswith("vendor-recharts-")), None)
    chart_renderer_file = next((p for n, p in js_files.items() if n.startswith("ChartRenderer-")), None)

    def _chunk_stat(p: Path | None) -> dict[str, Any] | None:
        if not p:
            return None
        b = p.read_bytes()
        return {
            "name": p.name,
            "kb": round(len(b) / 1024.0, 2),
            "gzip_kb": round(len(gzip.compress(b, compresslevel=6)) / 1024.0, 2),
        }

    return {
        "built": True,
        "js_chunk_count": len(js_files),
        "eager_initial_js_chunks": eager_detail,
        "eager_initial_js_total_kb": round(eager_raw / 1024.0, 2),
        "eager_initial_js_total_gzip_kb": round(eager_gz / 1024.0, 2),
        "recharts_in_index_html_preload": any("vendor-recharts" in n for n in eager_names),
        "index_static_recharts_import_count": len(static_recharts_imports),
        "lazy_chart_renderer_chunk": _chunk_stat(chart_renderer_file),
        "lazy_vendor_recharts_chunk": _chunk_stat(recharts_file),
        "total_js_kb": round(sum(p.stat().st_size for p in js_files.values()) / 1024.0, 2),
    }


def _bench_concurrency_stress(connector, conn_id: str, comp_schema: dict[str, Any]) -> dict[str, Any]:
    # Prepare isolated Dashboard + ResultStore populated with real RealEstateDB query outputs
    queries = [
        ("w_sales", "Total Booking Sales", "kpi", "SELECT SUM(total_sale_value) AS total_sale_value FROM booking"),
        ("w_rcpt", "Cleared Receipts Collected", "kpi", "SELECT SUM(amount) AS cleared_receipts FROM receipt WHERE receipt_status = 'Cleared'"),
        ("w_mo", "2024 Monthly Booking Sales", "chart", "SELECT DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) AS booking_month, SUM(total_sale_value) AS total_sale_value, COUNT(*) AS booking_count FROM booking WHERE booking_date >= '2024-01-01' AND booking_date < '2025-01-01' GROUP BY DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) ORDER BY booking_month"),
        ("w_proj", "Top 8 Projects", "chart", "SELECT TOP 8 p.project_name, SUM(b.total_sale_value) AS total_sale_value, COUNT(*) AS bookings FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name ORDER BY total_sale_value DESC"),
        ("w_canc", "Project Cancellation Rates", "chart", "SELECT p.project_name, 100.0 * SUM(CASE WHEN b.booking_status = 'Cancelled' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0) AS cancellation_rate_pct FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name"),
    ]
    td = tempfile.mkdtemp(prefix="atlas_p2_conc_")
    rs = ResultStore(Path(td) / "results")
    ds = DashboardStore(Path(td) / "dash.db")
    orch = DashboardOrchestrator(None, store=ds, result_store=rs)
    intel = DashboardIntelligenceService(ds)
    verifier = SQLVerifier()
    full_schema = {"sql": {"databases": {conn_id: comp_schema}}}
    verify_sql = (
        "SELECT TOP 5 p.project_name, SUM(b.total_sale_value) AS total_sale_value "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "GROUP BY p.project_name ORDER BY total_sale_value DESC"
    )

    widgets = []
    for wid, title, wtype, sql in queries:
        res = connector.execute_select(sql, params=[])
        snap = rs.materialize([{"columns": res["columns"], "rows": res["rows"]}], owner="1", scope="p2_conc")
        widgets.append({
            "id": wid, "title": title, "widget_type": wtype, "source_id": conn_id,
            "sql": sql, "status": "ready", "result_id": snap["result_id"],
            "layout": {"x": 0, "y": 0, "w": 6, "h": 4},
        })
    rec = ds.create_dashboard(
        owner_user_id=1, title="RealEstate Phase 2 Concurrency", description="",
        definition={"title": "RealEstate Phase 2 Concurrency"},
        widgets=widgets, filters=[], layout=[],
    )
    # Warm intelligence cache once before stress runs
    hydrated0 = orch.hydrate_dashboard(rec, 1)
    _ = intel.get_or_refresh(hydrated0, 1, schedule_background_qwen=False)

    # Pre-build small synthetic rows for ResultStore multi-user materialize + isolation checks
    synth_cols = ["city", "project", "sales", "bookings"]
    synth_rows = [{"city": f"City_{i % 6}", "project": f"Proj_{i % 12}", "sales": float((i + 1) * 1000), "bookings": i + 1} for i in range(150)]

    # Test single-flight concurrent cold schema refresh (10 threads simultaneously on empty cache)
    invalidate_cached_sql_schema()
    cache = get_schema_metadata_cache()
    cache.reset_stats()
    tsf = time.perf_counter()
    with ThreadPoolExecutor(max_workers=10) as pool:
        sf_results = list(pool.map(lambda _: inspect_sql_database(connector), range(10)))
    sf_wall_ms = round((time.perf_counter() - tsf) * 1000.0, 2)
    sf_stats = cache.stats()
    assert all(len(r["tables"]) == 30 for r in sf_results)

    levels: dict[str, Any] = {}
    for concurrency in (10, 25, 50):
        rss_before = _rss_mb()
        latencies: list[float] = []
        errors: list[str] = []
        isolation_checks = 0

        def _worker(idx: int) -> tuple[float, bool, str | None]:
            t0 = time.perf_counter()
            isolated_ok = False
            try:
                kind = idx % 4
                if kind == 0:
                    # Dashboard hydrate + intelligence
                    h = orch.hydrate_dashboard(rec, 1)
                    _ = intel.get_or_refresh(h, 1, schedule_background_qwen=False)
                elif kind == 1:
                    # Multi-user ResultStore materialize + own read + cross-user denial
                    owner = f"user_{(idx % 5) + 1}"
                    other = f"user_{((idx + 1) % 5) + 1}"
                    snap = rs.materialize([{"columns": synth_cols, "rows": synth_rows}], owner=owner, scope=f"c{concurrency}_{idx}")
                    rid = snap["result_id"]
                    p1 = rs.page(rid, owner, page=1)
                    assert p1["total_row_count"] == 150
                    try:
                        rs.page(rid, other, page=1)
                        return (time.perf_counter() - t0) * 1000.0, False, "owner_isolation_breach"
                    except ResultUnavailable:
                        isolated_ok = True
                elif kind == 2:
                    # SQL verification + analytical guard
                    v = verifier.verify(SQLQuery(sql=verify_sql, parameters=[], database_id=conn_id), full_schema)
                    chk = validate_analytical_sql(v.sql, v.schema, v.dialect, strict_fanout=True)
                    assert chk.passed
                else:
                    # Concurrent warm schema read
                    meta = inspect_sql_database(connector)
                    assert len(meta["tables"]) == 30
                return (time.perf_counter() - t0) * 1000.0, isolated_ok, None
            except Exception as exc:
                return (time.perf_counter() - t0) * 1000.0, isolated_ok, f"{type(exc).__name__}: {exc}"

        t_wall = time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futs = [pool.submit(_worker, i) for i in range(concurrency * 2)]
            for fut in as_completed(futs):
                lat, iso, err = fut.result()
                latencies.append(lat)
                if iso:
                    isolation_checks += 1
                if err:
                    errors.append(err)
        wall_s = max(1e-6, time.perf_counter() - t_wall)
        rss_after = _rss_mb()

        levels[f"c{concurrency}"] = {
            "concurrency": concurrency,
            "total_requests": concurrency * 2,
            "wall_ms": round(wall_s * 1000.0, 2),
            "throughput_rps": round((concurrency * 2) / wall_s, 2),
            "p50_ms": _pct(latencies, 50),
            "p95_ms": _pct(latencies, 95),
            "p99_ms": _pct(latencies, 99),
            "error_count": len(errors),
            "errors_sample": errors[:3],
            "owner_isolation_verified_count": isolation_checks,
            "rss_before_mb": rss_before,
            "rss_after_mb": rss_after,
            "rss_delta_mb": round(rss_after - rss_before, 2),
        }

    # LRU cache eviction & boundedness check (>128 entries)
    with rs._page_cache_lock:
        rs._page_cache.clear()
    for i in range(150):
        _ = rs.materialize([{"columns": ["k"], "rows": [{"k": i}]}], owner="evict_u", scope=f"e_{i}")
    with rs._page_cache_lock:
        cache_size_after_150 = len(rs._page_cache)

    return {
        "schema_singleflight_10_concurrent": {
            "wall_ms": sf_wall_ms,
            "reflections": sf_stats["reflections"],
            "singleflight_waits": sf_stats["singleflight_waits"],
            "hits": sf_stats["hits"],
        },
        "result_store_lru_after_150_snapshots": {
            "entries": cache_size_after_150,
            "max_entries": rs._PAGE_CACHE_MAX,
            "bounded_ok": cache_size_after_150 <= rs._PAGE_CACHE_MAX,
        },
        "levels": levels,
    }


def main() -> None:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "benchmarks/perf_phase2_after.json"
    import web_api.server as srv

    rss_start = _rss_mb()
    conns = srv.DBS.list_connections(1)
    target = next(r for r in conns if "realestate" in str(r.get("label") or r.get("database") or "").lower())
    conn_id = str(target["id"])

    mssql_bench, mssql_comp = _bench_dialect_introspection(
        lambda: srv.DBS.build_connector(1, conn_id),
        "MSSQL RealEstateDB (live)",
    )

    pg_url = make_url(config.DATABASE_URL)
    pg_bench, _ = _bench_dialect_introspection(
        lambda: SQLAlchemyConnector(
            pg_url.host or "localhost",
            pg_url.port or 5432,
            pg_url.username or "postgres",
            pg_url.password or "",
            pg_url.database or "atlas_ai",
            connection_id="pg_app_bench",
            label="PostgreSQL atlas_ai",
            dialect="postgresql",
        ),
        "PostgreSQL atlas_ai (live)",
    )

    mysql_bench = {
        "status": "skipped_no_configured_datasource",
        "reason": "MySQL80 local service detected on port 3306, but no MySQL datasource or credentials are configured in Atlas or .env; batched INFORMATION_SCHEMA query logic, composite PK/FK handling, and fallback are verified via deterministic unit tests.",
    }

    rs_bench = _bench_result_store_phase2()
    fe_bench = _bench_frontend_bundle_phase2()

    connector = srv.DBS.build_connector(1, conn_id)
    try:
        conc_bench = _bench_concurrency_stress(connector, conn_id, mssql_comp)
    finally:
        connector.close()

    report = {
        "rss_start_mb": rss_start,
        "schema_introspection_by_dialect": {
            "mssql": mssql_bench,
            "postgresql": pg_bench,
            "mysql": mysql_bench,
        },
        "result_store_phase2": rs_bench,
        "frontend_bundle_phase2": fe_bench,
        "concurrency_stress_phase2": conc_bench,
        "rss_end_mb": _rss_mb(),
    }

    out_path.parent.mkdir(exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
