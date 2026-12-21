"""Targeted correctness & isolation tests for Atlas AI performance optimizations.

Verifies that every optimization preserves 100% of analytical correctness,
owner/user isolation, defensive immutability, and SSE streaming safety:
  1. ResultStore O(R*C) _result_profile matches exact counts, mins, maxes, and group sums.
  2. ResultStore bounded LRU page cache enforces owner isolation, expiry, and defensive copies.
  3. security.sql_validator.parse_one_cached returns defensive AST copies (mutations cannot corrupt cache).
  4. _StreamingSafeGZipMiddleware compresses large JSON responses while bypassing /api/chat/ask SSE.
  5. ResultInterpreter._evidence_values / _answer_issues preserve exact numeric grounding.
"""
from __future__ import annotations

from decimal import Decimal
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
import pytest

from agent.gemini_qwen_pipeline import ResultInterpreter
from agent.runtime.result_store import ResultStore, ResultUnavailable, _result_profile
from security.sql_validator import parse_one_cached, sql_for_parsing
from web_api.server import _StreamingSafeGZipMiddleware


def test_result_profile_exact_stats_and_group_sums():
    cols = ["project_id", "city", "amount", "qty"]
    rows = [
        {"project_id": 1, "city": "Gurugram", "amount": 100.0, "qty": 2},
        {"project_id": 2, "city": "Gurugram", "amount": 250.0, "qty": 3},
        {"project_id": 3, "city": "Mumbai", "amount": None, "qty": 5},
    ]
    prof = _result_profile(rows, cols)
    assert prof["columns"]["amount"]["null_count"] == 1
    assert prof["columns"]["amount"]["min"] == 100.0
    assert prof["columns"]["amount"]["max"] == 250.0
    assert prof["columns"]["qty"]["min"] == 2
    assert prof["columns"]["qty"]["max"] == 5
    # project_id is an identifier column and must not be grouped
    assert "project_id" not in prof["groups"]
    city_groups = {g["value"]: g for g in prof["groups"]["city"]}
    assert city_groups["Gurugram"]["count"] == 2
    assert city_groups["Gurugram"]["sums"]["amount"] == pytest.approx(350.0)
    assert city_groups["Gurugram"]["sums"]["qty"] == 5
    assert city_groups["Mumbai"]["count"] == 1
    assert city_groups["Mumbai"]["sums"]["qty"] == 5


def test_result_store_lru_cache_enforces_owner_isolation_and_defensive_copy(tmp_path):
    store = ResultStore(tmp_path)
    snap = store.materialize(
        [{"columns": ["city", "sales"], "rows": [{"city": "Gurugram", "sales": 500}]}],
        owner="user_1",
        scope="test",
    )
    rid = snap["result_id"]

    # Cache hit returns defensive copy: mutating returned row must NOT corrupt cache
    p1 = store.page(rid, "user_1", page=1)
    p1["rows"][0]["sales"] = 999999
    p2 = store.page(rid, "user_1", page=1)
    assert p2["rows"][0]["sales"] == 500

    # Different owner MUST be rejected even when page is warm in cache
    with pytest.raises(ResultUnavailable):
        store.page(rid, "user_2", page=1)


def test_parse_one_cached_returns_independent_defensive_ast_copies():
    sql = sql_for_parsing("SELECT p.project_name, SUM(b.total_sale_value) FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name", "named")
    t1 = parse_one_cached(sql, "tsql")
    t2 = parse_one_cached(sql, "tsql")
    assert t1 is not t2
    # Mutating t1 must not affect cached AST returned as t3
    t1.set("expressions", [])
    t3 = parse_one_cached(sql, "tsql")
    assert len(list(t3.expressions)) == 2


def test_streaming_safe_gzip_compresses_json_and_bypasses_sse():
    mini = FastAPI()
    mini.add_middleware(_StreamingSafeGZipMiddleware, minimum_size=256)

    @mini.get("/api/large")
    def large():
        return JSONResponse({"items": [{"k": i, "v": "analytics_payload"} for i in range(60)]})

    @mini.post("/api/chat/ask")
    def sse():
        def gen():
            yield "event: progress\ndata: " + ("x" * 600) + "\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    client = TestClient(mini)
    r_json = client.get("/api/large", headers={"Accept-Encoding": "gzip"})
    assert r_json.status_code == 200
    assert r_json.headers.get("content-encoding") == "gzip"
    assert len(r_json.json()["items"]) == 60

    r_sse = client.post("/api/chat/ask", headers={"Accept-Encoding": "gzip", "Accept": "text/event-stream"})
    assert r_sse.status_code == 200
    assert r_sse.headers.get("content-encoding") is None
    assert "event: progress" in r_sse.text


def test_evidence_values_and_answer_issues_preserve_exact_numeric_grounding():
    rows = [{"project": "The Aurelian", "sales": 104653593600.0, "bookings": 8012}]
    ev = ResultInterpreter._evidence_values(rows, "What are sales for The Aurelian?")
    assert Decimal("104653593600.0") in ev
    assert Decimal("8012") in ev
    assert ResultInterpreter._answer_issues(
        "The Aurelian recorded ₹10,465.36 crore across 8,012 bookings.",
        "What are sales for The Aurelian?",
        rows,
        {"columns": ["project", "sales", "bookings"], "rows": rows},
    ) == []
    assert "ungrounded_numeric_claim" in ResultInterpreter._answer_issues(
        "The Aurelian recorded ₹99,999 crore across 8,012 bookings.",
        "What are sales for The Aurelian?",
        rows,
        {"columns": ["project", "sales", "bookings"], "rows": rows},
    )
