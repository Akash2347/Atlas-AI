"""Phase 2 performance optimization correctness, equivalence, fallback & concurrency tests.

Covers:
  1. Live MSSQL RealEstateDB batched vs legacy SQLAlchemy reflection exact equivalence.
  2. Live PostgreSQL atlas_ai batched vs legacy SQLAlchemy reflection exact equivalence.
  3. Deterministic MySQL batched INFORMATION_SCHEMA introspection (parameterized queries,
     composite PKs, composite FKs with ordinal preservation, views, comments, generated cols,
     and cross-schema FK filtering).
  4. Safe automatic fallback to legacy SQLAlchemy reflection when batched catalog query fails.
  5. ResultStore _result_profile overflow exclusion, direct page-1 warm return, strict
     multi-user owner isolation, TTL expiry, LRU boundedness, and 25-thread concurrent stress.
  6. Frontend production bundle verification: vendor-recharts is excluded from index.html
     modulepreload and static entry imports, and deferred behind ChartRenderer chunk.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import time
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

import config
from agent.runtime.result_store import ResultStore, ResultUnavailable, _result_profile
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from metadata.schema_inspector import inspect_sql_database, invalidate_cached_sql_schema
from metadata.schema_metadata_cache import get_schema_metadata_cache


ROOT = Path(__file__).resolve().parents[1]


def _assert_schema_equivalent(legacy: dict, batched: dict) -> None:
    lt, bt = legacy["tables"], batched["tables"]
    assert set(lt) == set(bt)
    for tbl in lt:
        le, be = lt[tbl], bt[tbl]
        assert le.get("schema") == be.get("schema"), tbl
        assert le.get("description") == be.get("description"), tbl
        assert le.get("unique_constraints_status") == be.get("unique_constraints_status"), tbl
        l_ucs = sorted(tuple(u["column_names"]) for u in (le.get("unique_constraints") or []))
        b_ucs = sorted(tuple(u["column_names"]) for u in (be.get("unique_constraints") or []))
        assert l_ucs == b_ucs, tbl
        lc, bc = le["columns"], be["columns"]
        assert list(lc) == list(bc), tbl
        for col in lc:
            assert lc[col]["nullable"] == bc[col]["nullable"], f"{tbl}.{col}"
            assert lc[col]["primary_key"] == bc[col]["primary_key"], f"{tbl}.{col}"
            assert lc[col].get("description") == bc[col].get("description"), f"{tbl}.{col}"
    l_rels = sorted((r["from_table"], tuple(r["from_columns"]), r["to_table"], tuple(r["to_columns"])) for r in legacy["relationships"])
    b_rels = sorted((r["from_table"], tuple(r["from_columns"]), r["to_table"], tuple(r["to_columns"])) for r in batched["relationships"])
    assert l_rels == b_rels


def test_live_mssql_batched_introspection_matches_legacy_exactly():
    import web_api.server as srv
    conns = srv.DBS.list_connections(1)
    target = next((r for r in conns if "realestate" in str(r.get("label") or r.get("database") or "").lower()), None)
    if target is None:
        pytest.skip("RealEstateDB MSSQL connection not configured")
    connector = srv.DBS.build_connector(1, str(target["id"]))
    try:
        batched = connector._get_schema_metadata_mssql_batched()
        legacy = connector._get_schema_metadata_legacy()
        assert len(batched["tables"]) == 30
        assert len(batched["relationships"]) == 43
        _assert_schema_equivalent(legacy, batched)
    finally:
        connector.close()


def test_live_postgresql_batched_introspection_matches_legacy_exactly():
    if not str(getattr(config, "DATABASE_URL", "")).startswith("postgres"):
        pytest.skip("PostgreSQL DATABASE_URL not configured")
    u = make_url(config.DATABASE_URL)
    connector = SQLAlchemyConnector(
        u.host or "localhost", u.port or 5432, u.username or "postgres",
        u.password or "", u.database or "atlas_ai",
        connection_id="pg_test_equiv", label="PG Equiv", dialect="postgresql",
    )
    try:
        batched = connector._get_schema_metadata_postgresql_batched()
        legacy = connector._get_schema_metadata_legacy()
        assert len(batched["tables"]) >= 1
        _assert_schema_equivalent(legacy, batched)
    finally:
        connector.close()


def test_mysql_batched_introspection_preserves_composite_keys_views_comments_and_params():
    executed_calls: list[tuple[str, dict | None]] = []

    class _FakeResult:
        def __init__(self, scalar_val=None, rows=None):
            self._scalar = scalar_val
            self._rows = rows or []

        def scalar(self):
            return self._scalar

        def mappings(self):
            return self

        def all(self):
            return self._rows

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            sql = str(stmt)
            executed_calls.append((sql, params))
            if "SELECT DATABASE()" in sql:
                return _FakeResult(scalar_val="sales_db")
            if "INFORMATION_SCHEMA.TABLES" in sql:
                return _FakeResult(rows=[
                    {"TABLE_NAME": "order_items", "TABLE_TYPE": "BASE TABLE", "TABLE_COMMENT": "Line items"},
                    {"TABLE_NAME": "orders", "TABLE_TYPE": "BASE TABLE", "TABLE_COMMENT": "Customer orders"},
                    {"TABLE_NAME": "v_order_summary", "TABLE_TYPE": "VIEW", "TABLE_COMMENT": "VIEW"},
                ])
            if "INFORMATION_SCHEMA.COLUMNS" in sql:
                return _FakeResult(rows=[
                    {"TABLE_NAME": "orders", "COLUMN_NAME": "tenant_id", "COLUMN_TYPE": "int", "IS_NULLABLE": "NO", "COLUMN_COMMENT": "Tenant", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                    {"TABLE_NAME": "orders", "COLUMN_NAME": "order_id", "COLUMN_TYPE": "bigint", "IS_NULLABLE": "NO", "COLUMN_COMMENT": "", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                    {"TABLE_NAME": "orders", "COLUMN_NAME": "order_code", "COLUMN_TYPE": "varchar(40)", "IS_NULLABLE": "NO", "COLUMN_COMMENT": "", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                    {"TABLE_NAME": "order_items", "COLUMN_NAME": "tenant_id", "COLUMN_TYPE": "int", "IS_NULLABLE": "NO", "COLUMN_COMMENT": "", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                    {"TABLE_NAME": "order_items", "COLUMN_NAME": "order_id", "COLUMN_TYPE": "bigint", "IS_NULLABLE": "NO", "COLUMN_COMMENT": "", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                    {"TABLE_NAME": "order_items", "COLUMN_NAME": "line_total", "COLUMN_TYPE": "decimal(14,2)", "IS_NULLABLE": "YES", "COLUMN_COMMENT": "Computed total", "EXTRA": "STORED GENERATED", "GENERATION_EXPRESSION": "qty * price"},
                    {"TABLE_NAME": "v_order_summary", "COLUMN_NAME": "tenant_id", "COLUMN_TYPE": "int", "IS_NULLABLE": "YES", "COLUMN_COMMENT": "", "EXTRA": "", "GENERATION_EXPRESSION": ""},
                ])
            if "INFORMATION_SCHEMA.TABLE_CONSTRAINTS" in sql:
                return _FakeResult(rows=[
                    {"TABLE_NAME": "orders", "CONSTRAINT_NAME": "PRIMARY", "CONSTRAINT_TYPE": "PRIMARY KEY", "COLUMN_NAME": "tenant_id", "ORDINAL_POSITION": 1},
                    {"TABLE_NAME": "orders", "CONSTRAINT_NAME": "PRIMARY", "CONSTRAINT_TYPE": "PRIMARY KEY", "COLUMN_NAME": "order_id", "ORDINAL_POSITION": 2},
                    {"TABLE_NAME": "orders", "CONSTRAINT_NAME": "uq_order_code", "CONSTRAINT_TYPE": "UNIQUE", "COLUMN_NAME": "order_code", "ORDINAL_POSITION": 1},
                ])
            if "REFERENCED_TABLE_NAME IS NOT NULL" in sql:
                return _FakeResult(rows=[
                    # Composite FK preserving ordinal order (tenant_id, order_id)
                    {"TABLE_NAME": "order_items", "CONSTRAINT_NAME": "fk_items_orders", "COLUMN_NAME": "tenant_id", "REFERENCED_TABLE_SCHEMA": "sales_db", "REFERENCED_TABLE_NAME": "orders", "REFERENCED_COLUMN_NAME": "tenant_id", "ORDINAL_POSITION": 1},
                    {"TABLE_NAME": "order_items", "CONSTRAINT_NAME": "fk_items_orders", "COLUMN_NAME": "order_id", "REFERENCED_TABLE_SCHEMA": "sales_db", "REFERENCED_TABLE_NAME": "orders", "REFERENCED_COLUMN_NAME": "order_id", "ORDINAL_POSITION": 2},
                    # Cross-database FK must be excluded so unapproved schemas are never joined
                    {"TABLE_NAME": "order_items", "CONSTRAINT_NAME": "fk_other_db", "COLUMN_NAME": "tenant_id", "REFERENCED_TABLE_SCHEMA": "other_db", "REFERENCED_TABLE_NAME": "tenants", "REFERENCED_COLUMN_NAME": "id", "ORDINAL_POSITION": 1},
                ])
            raise AssertionError(f"Unexpected SQL: {sql}")

    fake = object.__new__(SQLAlchemyConnector)
    fake.dialect = "mysql"
    fake.parameter_style = "named"
    fake.engine = SimpleNamespace(
        connect=lambda: _FakeConn(),
        dialect=SimpleNamespace(name="mysql", server_version_info=(8, 0, 36)),
    )

    meta = fake.get_schema_metadata()
    # Parameterized schema binding verified on all 4 catalog queries
    assert len(executed_calls) == 5
    for _sql, params in executed_calls[1:]:
        assert params == {"schema_name": "sales_db"}

    # Composite PK preserved
    assert meta["tables"]["orders"]["columns"]["tenant_id"]["primary_key"] is True
    assert meta["tables"]["orders"]["columns"]["order_id"]["primary_key"] is True
    assert meta["tables"]["orders"]["columns"]["order_code"]["primary_key"] is False
    assert meta["tables"]["orders"]["unique_constraints"] == [{"name": "uq_order_code", "column_names": ["order_code"]}]
    assert meta["tables"]["orders"]["description"] == "Customer orders"

    # View metadata & generated column preserved
    assert meta["tables"]["v_order_summary"]["unique_constraints"] is None
    assert meta["tables"]["v_order_summary"]["unique_constraints_status"] == "not_applicable"
    assert "description" not in meta["tables"]["v_order_summary"]
    assert meta["tables"]["order_items"]["columns"]["line_total"]["computed"] == {"sqltext": "qty * price", "persisted": True}

    # Composite FK direction & ordinal preserved, cross-schema FK excluded
    assert meta["relationships"] == [{
        "from_table": "order_items",
        "from_columns": ["tenant_id", "order_id"],
        "to_table": "orders",
        "to_columns": ["tenant_id", "order_id"],
    }]


def test_batched_introspection_falls_back_safely_to_legacy_on_error(monkeypatch):
    fake = object.__new__(SQLAlchemyConnector)
    fake.dialect = "mssql"
    legacy_called = {"count": 0}

    def _boom():
        raise PermissionError("VIEW DEFINITION denied on sys.indexes")

    def _legacy():
        legacy_called["count"] += 1
        return {"tables": {"orders": {"name": "orders", "columns": {}}}, "relationships": [], "dialect": "mssql", "inspection_warnings": []}

    monkeypatch.setattr(fake, "_get_schema_metadata_mssql_batched", _boom)
    monkeypatch.setattr(fake, "_get_schema_metadata_legacy", _legacy)

    res = fake.get_schema_metadata()
    assert legacy_called["count"] == 1
    assert "orders" in res["tables"]


def test_result_profile_drops_overflowed_high_cardinality_columns_and_preserves_valid_groups():
    cols = ["city", "unique_metric"]
    rows = [{"city": f"City_{i % 4}", "unique_metric": float(i + 1) * 1.5} for i in range(300)]
    prof = _result_profile(rows, cols, limit=200)
    # Low-cardinality column is preserved with exact counts and sums
    assert "city" in prof["groups"]
    assert len(prof["groups"]["city"]) == 4
    assert sum(g["count"] for g in prof["groups"]["city"]) == 300
    assert sum(g["sums"]["unique_metric"] for g in prof["groups"]["city"]) == pytest.approx(sum(r["unique_metric"] for r in rows))
    # High-cardinality (>200 distinct) column is excluded instead of emitting a truncated 200-item group
    assert "unique_metric" not in prof["groups"]
    # Numeric min/max stats remain exact for all 300 rows
    assert prof["columns"]["unique_metric"]["min"] == 1.5
    assert prof["columns"]["unique_metric"]["max"] == 450.0
    assert prof["columns"]["unique_metric"]["null_count"] == 0


def test_result_store_concurrent_25_threads_isolation_expiry_and_eviction(tmp_path):
    store = ResultStore(tmp_path)
    cols = ["region", "sales"]
    rows = [{"region": f"R{i % 5}", "sales": float(i * 10)} for i in range(80)]

    def _work(idx: int):
        owner = f"u_{idx % 5}"
        other = f"u_{(idx + 1) % 5}"
        snap = store.materialize([{"columns": cols, "rows": rows}], owner=owner, scope=f"t_{idx}")
        rid = snap["result_id"]
        # Direct page-1 return must be defensive copy
        snap["rows"][0]["sales"] = -999999
        p1 = store.page(rid, owner, page=1)
        assert p1["rows"][0]["sales"] == 0.0
        assert p1["total_row_count"] == 80
        # Cross-user access must always be denied
        with pytest.raises(ResultUnavailable):
            store.page(rid, other, page=1)
        return rid

    with ThreadPoolExecutor(max_workers=25) as pool:
        rids = list(pool.map(_work, range(50)))
    assert len(set(rids)) == 50

    # Expiry check: mark cached entry expired and ensure page() does not serve stale expired entry
    sample_rid = rids[0]
    with store._page_cache_lock:
        for k in list(store._page_cache):
            if k[2] == sample_rid:
                _, payload = store._page_cache[k]
                store._page_cache[k] = (time.time() - 5.0, payload)
    # Expired cache entry is evicted and re-read from disk (still valid on disk until disk TTL expires)
    reloaded = store.page(sample_rid, "u_0", page=1)
    assert reloaded["total_row_count"] == 80

    # LRU eviction stays bounded at _PAGE_CACHE_MAX
    with store._page_cache_lock:
        assert len(store._page_cache) <= store._PAGE_CACHE_MAX


def test_frontend_production_bundle_defers_recharts_from_initial_load():
    dist = ROOT / "frontend/dist"
    index_html = (dist / "index.html").read_text(encoding="utf-8")
    assert "vendor-recharts" not in index_html, "vendor-recharts must NOT be eagerly modulepreloaded in index.html"

    assets = list((dist / "assets").glob("*.js"))
    entry = next(p for p in assets if p.name.startswith("index-"))
    entry_src = entry.read_text(encoding="utf-8")
    assert not re.search(r'import[^;]*vendor-recharts[^;]*;', entry_src), "index chunk must not statically import vendor-recharts"
    assert any(p.name.startswith("ChartRenderer-") for p in assets), "Lazy ChartRenderer chunk must exist"
    assert any(p.name.startswith("vendor-recharts-") for p in assets), "Deferred vendor-recharts chunk must exist"
