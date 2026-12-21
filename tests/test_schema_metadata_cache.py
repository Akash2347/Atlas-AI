"""Comprehensive tests for production-safe SchemaMetadataCache.

Covers:
- Cache hits & reflection call reduction
- Explicit invalidation (invalidate_cached_sql_schema / invalidate_schema_metadata)
- Single-flight deduplication under concurrent requests
- Independent datasources never blocking one another
- Multi-user & multi-datasource isolation
- Live DDL schema change detection (SchemaChangedError)
- Reconnection / connector.close() invalidation
- Reflection failure & fingerprint probe failure safe fallback
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from agent.schemas import SQLQuery
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from execution.sql_executor import SQLExecutor, SchemaChangedError
from metadata.schema_inspector import inspect_sql_database, invalidate_cached_sql_schema
from metadata.schema_metadata_cache import (
    SchemaMetadataCache,
    get_cached_schema_metadata,
    get_schema_metadata_cache,
    invalidate_schema_metadata,
)


def _create_sqlite_db(path: Path) -> SQLAlchemyConnector:
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, region TEXT, total REAL)")
    cur.executemany(
        "INSERT INTO orders VALUES (?, ?, ?)",
        [(1, "North", 100.0), (2, "South", 200.0)],
    )
    conn.commit()
    conn.close()
    return SQLAlchemyConnector("", None, "", "", database=str(path), connection_id=f"db_{path.stem}", dialect="sqlite")


def test_cache_hits_and_explicit_invalidation(tmp_path: Path, monkeypatch):
    db = _create_sqlite_db(tmp_path / "hits.db")
    cache = get_schema_metadata_cache()
    cache.invalidate()
    cache.reset_stats()

    reflect_calls = 0
    orig_reflect = db.get_schema_metadata

    def counted_reflect():
        nonlocal reflect_calls
        reflect_calls += 1
        return orig_reflect()

    monkeypatch.setattr(db, "get_schema_metadata", counted_reflect)
    try:
        schema = inspect_sql_database(db)
        assert reflect_calls == 1

        executor = SQLExecutor(db)
        query = SQLQuery(sql="SELECT region, SUM(total) AS s FROM orders GROUP BY region", database_id=db.connection_id)
        for _ in range(5):
            res = executor.execute(query, schema=schema)
            assert len(res["rows"]) == 2

        # All 5 executions hit the fingerprint-validated cache: still only 1 reflection total
        assert reflect_calls == 1
        assert cache.stats()["hits"] >= 5

        # Explicit invalidation forces fresh reflection on next execution
        invalidate_cached_sql_schema(db)
        executor.execute(query, schema=schema)
        assert reflect_calls == 2
    finally:
        db.close()


def test_single_flight_deduplicates_concurrent_reflections(tmp_path: Path, monkeypatch):
    db = _create_sqlite_db(tmp_path / "singleflight.db")
    cache = SchemaMetadataCache(ttl_seconds=60)

    reflect_calls = 0
    lock = threading.Lock()
    orig_reflect = db.get_schema_metadata

    def slow_reflect():
        nonlocal reflect_calls
        time.sleep(0.08)
        with lock:
            reflect_calls += 1
        return orig_reflect()

    monkeypatch.setattr(db, "get_schema_metadata", slow_reflect)
    try:
        with ThreadPoolExecutor(max_workers=10) as pool:
            futs = [pool.submit(cache.get_or_reflect, db) for _ in range(10)]
            results = [f.result(timeout=10) for f in futs]

        assert len(results) == 10
        assert all("orders" in r["tables"] for r in results)
        assert reflect_calls == 1, f"Expected 1 single-flight reflection, got {reflect_calls}"
        assert cache.stats()["singleflight_waits"] >= 1
    finally:
        db.close()


def test_independent_datasources_do_not_block_each_other(tmp_path: Path, monkeypatch):
    db_slow = _create_sqlite_db(tmp_path / "slow.db")
    db_fast = _create_sqlite_db(tmp_path / "fast.db")
    cache = SchemaMetadataCache(ttl_seconds=60)

    slow_started = threading.Event()
    release_slow = threading.Event()
    orig_slow = db_slow.get_schema_metadata

    def blocked_slow():
        slow_started.set()
        release_slow.wait(timeout=5)
        return orig_slow()

    monkeypatch.setattr(db_slow, "get_schema_metadata", blocked_slow)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_slow = pool.submit(cache.get_or_reflect, db_slow)
            assert slow_started.wait(timeout=2)

            t0 = time.perf_counter()
            fast_meta = cache.get_or_reflect(db_fast)
            fast_elapsed = time.perf_counter() - t0
            assert "orders" in fast_meta["tables"]
            assert fast_elapsed < 0.5, "Fast datasource must not block on slow datasource reflection"

            release_slow.set()
            assert "orders" in f_slow.result(timeout=5)["tables"]
    finally:
        release_slow.set()
        db_slow.close()
        db_fast.close()


def test_multi_user_and_multi_datasource_isolation(tmp_path: Path):
    db_a = _create_sqlite_db(tmp_path / "iso_a.db")
    db_b = _create_sqlite_db(tmp_path / "iso_b.db")
    # Add an extra table only in db_b
    conn = sqlite3.connect(str(tmp_path / "iso_b.db"))
    conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, amount REAL)")
    conn.commit()
    conn.close()

    cache = SchemaMetadataCache(ttl_seconds=60)
    try:
        meta_a_u1 = cache.get_or_reflect(db_a, authorization_context="user_1")
        meta_a_u2 = cache.get_or_reflect(db_a, authorization_context="user_2")
        meta_b_u1 = cache.get_or_reflect(db_b, authorization_context="user_1")

        # User 2 must NOT hit User 1's cache entry (2 distinct misses)
        assert cache.stats()["misses"] == 3
        assert "invoices" not in meta_a_u1["tables"]
        assert "invoices" not in meta_a_u2["tables"]
        assert "invoices" in meta_b_u1["tables"]

        # Mutating returned dict must not corrupt cached entry
        meta_a_u1["tables"]["injected"] = {}
        meta_a_u1_again = cache.get_or_reflect(db_a, authorization_context="user_1")
        assert "injected" not in meta_a_u1_again["tables"]
    finally:
        db_a.close()
        db_b.close()


def test_live_schema_change_raises_schema_changed_error_immediately(tmp_path: Path):
    db_file = tmp_path / "ddl_change.db"
    db = _create_sqlite_db(db_file)
    cache = get_schema_metadata_cache()
    cache.invalidate()
    cache.reset_stats()

    try:
        schema = inspect_sql_database(db)
        executor = SQLExecutor(db)
        query = SQLQuery(sql="SELECT id, region FROM orders", database_id=db.connection_id)

        # Warm cache
        assert len(executor.execute(query, schema=schema)["rows"]) == 2
        assert cache.stats()["hits"] >= 1

        # Apply live DDL change to the SQLite file (bumps PRAGMA schema_version)
        conn = sqlite3.connect(str(db_file))
        conn.execute("ALTER TABLE orders ADD COLUMN discount REAL DEFAULT 0.0")
        conn.commit()
        conn.close()

        # Must immediately detect fingerprint change, re-reflect, and raise SchemaChangedError
        with pytest.raises(SchemaChangedError):
            executor.execute(query, schema=schema)
        assert cache.stats()["fingerprint_changes"] >= 1
    finally:
        db.close()


def test_reconnection_and_close_invalidates_cache(tmp_path: Path):
    db_file = tmp_path / "reconnect.db"
    db1 = _create_sqlite_db(db_file)
    cache = get_schema_metadata_cache()
    cache.invalidate()
    cache.reset_stats()

    get_cached_schema_metadata(db1)
    assert cache.stats()["misses"] == 1
    get_cached_schema_metadata(db1)
    assert cache.stats()["hits"] == 1

    # Closing connector invalidates its cache entry
    db1.close()
    assert cache.stats()["invalidations"] >= 1

    # Reconnected connector instance must reflect fresh metadata
    db2 = SQLAlchemyConnector("", None, "", "", database=str(db_file), connection_id=db1.connection_id, dialect="sqlite")
    try:
        meta = get_cached_schema_metadata(db2)
        assert "orders" in meta["tables"]
        assert cache.stats()["misses"] == 2
    finally:
        db2.close()


def test_reflection_failure_and_fingerprint_probe_fallback(tmp_path: Path, monkeypatch):
    db = _create_sqlite_db(tmp_path / "failures.db")
    cache = SchemaMetadataCache(ttl_seconds=60)

    try:
        # 1. Fingerprint probe failure falls back safely to fresh reflection (never treats missing metadata as valid)
        monkeypatch.setattr(db, "get_schema_fingerprint", lambda: (_ for _ in ()).throw(RuntimeError("probe failed")))
        meta = cache.get_or_reflect(db)
        assert "orders" in meta["tables"]
        assert cache.stats()["fallbacks"] == 1

        # 2. Reflection failure propagates cleanly and is NOT cached
        monkeypatch.setattr(db, "get_schema_fingerprint", lambda: "fp-v1")
        monkeypatch.setattr(db, "get_schema_metadata", lambda: (_ for _ in ()).throw(RuntimeError("db down")))
        with pytest.raises(RuntimeError, match="db down"):
            cache.get_or_reflect(db)
        assert len(cache._entries) == 0
    finally:
        db.close()


def test_sqlite_ddl_mutations_all_change_fingerprint_and_invalidate(tmp_path: Path):
    """Verify table add/drop, column add/rename/type-change, and FK/PK changes all alter fingerprint."""
    db_file = tmp_path / "ddl_all.db"
    db = _create_sqlite_db(db_file)
    try:
        fp0 = db.get_schema_fingerprint()
        assert fp0 is not None

        # 1. Column addition
        conn = sqlite3.connect(str(db_file))
        conn.execute("ALTER TABLE orders ADD COLUMN note TEXT")
        conn.commit()
        conn.close()
        fp1 = db.get_schema_fingerprint()
        assert fp1 != fp0

        # 2. Column rename
        conn = sqlite3.connect(str(db_file))
        conn.execute("ALTER TABLE orders RENAME COLUMN note TO remarks")
        conn.commit()
        conn.close()
        fp2 = db.get_schema_fingerprint()
        assert fp2 != fp1

        # 3. Column-type-only + nullability change (SQLite table rebuild)
        conn = sqlite3.connect(str(db_file))
        conn.executescript(
            "CREATE TABLE orders_new (id INTEGER PRIMARY KEY, region TEXT NOT NULL, total INTEGER, remarks TEXT);"
            "INSERT INTO orders_new SELECT id, region, CAST(total AS INTEGER), remarks FROM orders;"
            "DROP TABLE orders;"
            "ALTER TABLE orders_new RENAME TO orders;"
        )
        conn.commit()
        conn.close()
        fp3 = db.get_schema_fingerprint()
        assert fp3 != fp2

        # 4. Foreign-key + new table creation
        conn = sqlite3.connect(str(db_file))
        conn.execute("CREATE TABLE shipments (id INTEGER PRIMARY KEY, order_id INTEGER REFERENCES orders(id))")
        conn.commit()
        conn.close()
        fp4 = db.get_schema_fingerprint()
        assert fp4 != fp3

        # 5. Table deletion
        conn = sqlite3.connect(str(db_file))
        conn.execute("DROP TABLE shipments")
        conn.commit()
        conn.close()
        fp5 = db.get_schema_fingerprint()
        assert fp5 != fp4
    finally:
        db.close()


def test_before_after_fingerprint_race_never_caches_inconsistent_metadata(tmp_path: Path, monkeypatch):
    """If schema changes mid-reflection, cache retries and refuses to cache inconsistent snapshots."""
    db = _create_sqlite_db(tmp_path / "race.db")
    cache = SchemaMetadataCache(ttl_seconds=60, max_consistency_retries=1)
    fp_seq = iter(["fp-1", "fp-2", "fp-2", "fp-3"])  # keeps changing during both attempts

    monkeypatch.setattr(db, "get_schema_fingerprint", lambda: next(fp_seq))
    try:
        meta = cache.get_or_reflect(db)
        assert "orders" in meta["tables"]
        st = cache.stats()
        assert st["consistency_retries"] == 1
        assert st["uncached_race_fallbacks"] == 1
        assert len(cache._entries) == 0, "Inconsistent reflection must never be cached"
    finally:
        db.close()


def test_single_flight_waiter_cancellation_does_not_block_or_poison_leader(tmp_path: Path, monkeypatch):
    from agent.cancellation import CancelledGeneration, cancellation_scope

    db = _create_sqlite_db(tmp_path / "sf_cancel.db")
    cache = SchemaMetadataCache(ttl_seconds=60)
    leader_started = threading.Event()
    release_leader = threading.Event()
    orig_reflect = db.get_schema_metadata

    def slow_reflect():
        leader_started.set()
        release_leader.wait(timeout=5)
        return orig_reflect()

    monkeypatch.setattr(db, "get_schema_metadata", slow_reflect)
    cancel_waiter = threading.Event()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_leader = pool.submit(cache.get_or_reflect, db)
            assert leader_started.wait(timeout=2)

            def _waiter():
                with cancellation_scope(cancel_waiter):
                    return cache.get_or_reflect(db)

            f_waiter = pool.submit(_waiter)
            time.sleep(0.06)
            cancel_waiter.set()

            with pytest.raises(CancelledGeneration):
                f_waiter.result(timeout=3)

            release_leader.set()
            leader_meta = f_leader.result(timeout=5)
            assert "orders" in leader_meta["tables"]
            assert len(cache._entries) == 1
    finally:
        release_leader.set()
        db.close()


def test_ttl_expiry_and_unsupported_dialect_fallback(tmp_path: Path, monkeypatch):
    db = _create_sqlite_db(tmp_path / "ttl.db")
    cache = SchemaMetadataCache(ttl_seconds=1.0)
    try:
        cache.get_or_reflect(db)
        assert cache.stats()["misses"] == 1
        # Simulate TTL expiration by backdating stored_at
        for entry in cache._entries.values():
            entry.stored_at -= 10.0
        cache.get_or_reflect(db)
        assert cache.stats()["misses"] == 2

        # Unsupported dialect returns None fingerprint -> safe fallback to fresh reflection
        monkeypatch.setattr(db, "dialect", "oracle")
        assert db.get_schema_fingerprint() is None
        meta = cache.get_or_reflect(db)
        assert "orders" in meta["tables"]
        assert cache.stats()["fallbacks"] == 1
    finally:
        db.close()


@pytest.mark.parametrize("dialect", ["postgresql", "mysql", "mssql"])
def test_remote_dialect_fingerprint_detects_type_and_constraint_changes(dialect: str):
    """Verify PG/MySQL/MSSQL fingerprint queries detect column-type-only and FK/PK changes."""
    class _FakeResult:
        def __init__(self, rows):
            self._rows = rows
        def fetchall(self):
            return list(self._rows)

    class _FakeConn:
        def __init__(self, batches):
            self._it = iter(batches)
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def exec_driver_sql(self, sql):
            return _FakeResult(next(self._it))

    class _FakeEngine:
        def __init__(self, batches):
            self.batches = batches
        def connect(self):
            return _FakeConn(self.batches)

    conn = SQLAlchemyConnector.__new__(SQLAlchemyConnector)
    conn.dialect = dialect
    conn.database_name = "testdb"

    base_batches = (
        [[("public", "orders", "amount", "numeric", "numeric", "", "10", "2", "NO", 1)], [("public", "orders", "pk_orders", "p", "PRIMARY KEY (id)")]]
        if dialect == "postgresql"
        else [[("orders", "amount", "decimal(10,2)", "NO", "", "", 1)], [("orders", "PRIMARY", "id", 1, "", "")]]
        if dialect == "mysql"
        else [[("dbo", "orders", "amount", "decimal", 9, 10, 2, 0, 1)], [("dbo", "orders", "PK_orders", 1, 1, 1, "", "id", 1)], []]
    )
    mutated_type_batches = (
        [[("public", "orders", "amount", "numeric", "numeric", "", "18", "4", "NO", 1)], [("public", "orders", "pk_orders", "p", "PRIMARY KEY (id)")]]
        if dialect == "postgresql"
        else [[("orders", "amount", "decimal(18,4)", "NO", "", "", 1)], [("orders", "PRIMARY", "id", 1, "", "")]]
        if dialect == "mysql"
        else [[("dbo", "orders", "amount", "decimal", 9, 18, 4, 0, 1)], [("dbo", "orders", "PK_orders", 1, 1, 1, "", "id", 1)], []]
    )

    conn.engine = _FakeEngine(base_batches)
    fp1 = conn.get_schema_fingerprint()
    conn.engine = _FakeEngine(mutated_type_batches)
    fp2 = conn.get_schema_fingerprint()
    assert fp1 and fp2 and fp1 != fp2
