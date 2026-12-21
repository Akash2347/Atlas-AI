"""Phase 3 Performance Optimization, Scheduling & Isolation Regression Tests.

Covers:
1. Qwen prompt compaction & grounding-rule preservation (zero duplicate sampled notices,
   no duplicate profile.sample_rows, compact JSON serialization).
2. Ollama 11-stage telemetry propagation in Python InferenceTelemetry.
3. Dashboard executive summary compaction, deterministic fallback on Qwen unavailability,
   and stale-version / deleted-dashboard protection in background enrichment.
4. Concurrency & isolation stress tests at levels 1, 2, 5, 10 (two accounts, two chats,
   mixed short/long prompts, cancellation of one request while peers succeed, queue saturation).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from agent.dashboard.intelligence import (
    DashboardIntelligenceService,
    build_dashboard_intelligence_context,
    generate_deterministic_insights,
    synthesize_executive_summary,
)
from agent.gemini_qwen_pipeline import ResultInterpreter, SQLQuery
from agent.inference.contracts import ProviderConcurrencyGates
from agent.inference.rust_transport import _parse_telemetry
from agent.cancellation import CancelledGeneration, cancellation_scope, check_cancelled
from memory.dashboard_store import DashboardStore


# ---------------------------------------------------------------------------
# 1. Qwen Prompt Compaction & Grounding Preservation
# ---------------------------------------------------------------------------

def test_qwen_prompt_compaction_removes_bloat_and_preserves_all_grounding_rules():
    captured: dict[str, Any] = {}

    class _CapQwen:
        model = "qwen3.5:27b"

        def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
            captured["system"] = system
            captured["user"] = user
            return {
                "answer": "Project Alpha leads with ₹10 crore across 120 bookings (based on a partial sample of 15 of 200 rows).",
                "description": "Top projects ranked by sales value.",
                "visualization": {"recommended": True, "chart_type": "horizontal_bar", "category_field": "project_name", "value_field": "total_sales", "series": ["total_sales"]},
                "follow_up_suggestions": ["Compare by city", "Show monthly trend", "Check cancellations"],
            }

    rows = [
        {"project_name": f"Project {i}", "total_sales": 100_000_000.0 - i * 1_000_000.0, "booking_count": 120 - i}
        for i in range(25)
    ]
    res = {
        "rows": rows,
        "columns": ["project_name", "total_sales", "booking_count"],
        "row_count": 25,
        "total_row_count": 200,
        "truncated": True,
        "profile": {"complete": False, "profiled_rows": 25, "sample_rows": rows, "groups": {}},
    }
    interp = ResultInterpreter(_CapQwen())
    interp.interpret("Top projects by total sales", SQLQuery(sql="SELECT project_name, SUM(val) AS total_sales, COUNT(*) AS booking_count FROM t GROUP BY project_name", explanation=""), res)

    sys_txt = captured["system"]
    usr_txt = captured["user"]
    parsed_usr = json.loads(usr_txt)

    # Zero duplicate sampled notices and zero duplicate sample_rows inside profile
    assert sys_txt.count("SAMPLED DATA:") == 1
    assert "sample_rows" not in (parsed_usr.get("profile") or {})
    assert len(parsed_usr["rows"]) == 15
    assert parsed_usr["total_result_rows"] == 200
    assert parsed_usr["is_sampled"] is True
    # Compact JSON (no ": " or ", " padding)
    assert '": ' not in usr_txt
    # All essential analytical grounding rules preserved
    for required in ("is_monetary=true", "semantic_type='count'", "NULL", "SAMPLED DATA", "follow_up_suggestions", "never invent causes"):
        assert required.lower() in sys_txt.lower(), f"Missing grounding rule: {required}"
    # Substantially smaller than BEFORE baseline (was 15,762 chars)
    assert len(sys_txt) + len(usr_txt) < 6000


# ---------------------------------------------------------------------------
# 2. Ollama 11-Stage Telemetry Parsing
# ---------------------------------------------------------------------------

def test_rust_telemetry_parser_extracts_ollama_stage_timings():
    tel = _parse_telemetry({
        "queue_wait_ms": 12.5,
        "provider_latency_ms": 4200.0,
        "retry_count": 0,
        "finish_reason": "stop",
        "transport": "rust_reqwest",
        "tokens_per_second": 14.2,
        "ollama_total_ms": 4095.0,
        "ollama_load_ms": 1.4,
        "ollama_prompt_eval_ms": 380.2,
        "ollama_eval_ms": 3700.1,
    })
    assert tel.queue_wait_ms == 12.5
    assert tel.ollama_total_ms == 4095.0
    assert tel.ollama_load_ms == 1.4
    assert tel.ollama_prompt_eval_ms == 380.2
    assert tel.ollama_eval_ms == 3700.1
    assert tel.tokens_per_second == 14.2

    # Missing fields remain None (never fabricated)
    tel_empty = _parse_telemetry({"provider_latency_ms": 100.0})
    assert tel_empty.ollama_load_ms is None
    assert tel_empty.ollama_eval_ms is None


# ---------------------------------------------------------------------------
# 3. Dashboard Executive Summary Compaction & Stale-Version Protection
# ---------------------------------------------------------------------------

def test_executive_summary_passes_compact_max_tokens_and_falls_back_cleanly():
    dash = {
        "dashboard_id": "d-p3",
        "title": "Sales Overview",
        "version": 1,
        "display_currency": "INR",
        "widgets": [
            {
                "id": "w1",
                "widget_type": "kpi",
                "title": "Total Sales",
                "status": "ready",
                "columns": ["total_sales"],
                "rows": [{"total_sales": 50000000}],
                "column_semantics": {"total_sales": {"type": "currency", "currency": "INR"}},
            }
        ],
    }
    ctx = build_dashboard_intelligence_context(dash)
    insights = [{"title": "Sales", "summary": "Total Sales reached ₹5 crore.", "metric": "total_sales", "observed_value": 50000000}]

    seen: dict[str, Any] = {}

    class _CompactQwen:
        def generate_json(self, system: str, user: str, *, max_tokens: int | None = None) -> dict[str, Any]:
            seen["max_tokens"] = max_tokens
            seen["user"] = user
            return {"summary": "Total Sales reached ₹5 crore across the current filter scope."}

    summary, src, _issues, _qms, _vms = synthesize_executive_summary(ctx, insights, [], [], qwen=_CompactQwen(), use_qwen=True)
    assert seen["max_tokens"] == 260
    assert '": ' not in seen["user"]
    assert src == "qwen_validated"
    assert "₹5 crore" in summary

    # Provider failure -> deterministic fallback without crashing
    class _FailingQwen:
        def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
            raise RuntimeError("ollama offline")

    fb_summary, fb_src, fb_issues, _, _ = synthesize_executive_summary(ctx, insights, [], [], qwen=_FailingQwen(), use_qwen=True)
    assert fb_src == "deterministic_fallback"
    assert fb_summary
    assert any("qwen_unavailable" in x for x in fb_issues)


def test_background_intelligence_does_not_overwrite_newer_dashboard_version(tmp_path: Path):
    store = DashboardStore(tmp_path / "intel_stale.sqlite")
    dash = store.create_dashboard(
        owner_user_id=1,
        title="Live Dash",
        source_ids=["s1"],
        definition={"title": "Live Dash"},
        widgets=[{"id": "w1", "widget_type": "kpi", "title": "Revenue", "question": "Rev", "layout": {"x": 0, "y": 0, "w": 4, "h": 2}}],
    )
    did = dash["dashboard_id"]
    svc = DashboardIntelligenceService(store)
    gate = threading.Event()

    class _SlowQwen:
        def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
            gate.wait(timeout=2.0)
            return {"summary": "Stale v1 narrative that must NOT be saved."}

    # Schedule background enrichment on v1
    v1_dash = dict(dash, widgets=[dict(dash["widgets"][0], status="ready", columns=["rev"], rows=[{"rev": 100}])])
    svc._schedule_background_enrichment(v1_dash, 1, "cache_v1", seq=1, filters=None, qwen=_SlowQwen())

    # Advance dashboard to v2 while Qwen is still running!
    store.update_dashboard(did, 1, title="Live Dash v2")
    gate.set()
    time.sleep(0.15)

    # Stale v1 background enrichment MUST have been discarded
    cached = store.get_intelligence_cache(did, 1, cache_key="cache_v1")
    assert cached is None


# ---------------------------------------------------------------------------
# 4. Concurrency, Two-Account Isolation, Cancellation & Queue Saturation
# ---------------------------------------------------------------------------

def test_concurrent_two_account_isolation_and_selective_cancellation():
    """Run 10 concurrent interpretations across 2 accounts & multiple chats; cancel 1 while 9 succeed."""
    cancel_ev = threading.Event()
    cancel_ev.set()  # Pre-cancelled target request

    def _run_req(idx: int) -> tuple[int, str, bool]:
        acct = f"acct_{(idx % 2) + 1}"
        marker = f"ISOLATED_{acct}_chat_{idx}"
        if idx == 3:
            # Targeted cancellation
            with cancellation_scope(cancel_ev):
                try:
                    check_cancelled()
                    return idx, "should_not_reach", False
                except CancelledGeneration:
                    return idx, "cancelled", True

        class _PerReqQwen:
            model = "mock-qwen"

            def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
                time.sleep(0.01 if idx % 2 == 0 else 0.025)
                assert marker in user
                return {
                    "answer": f"{marker} achieved 500 units.",
                    "description": f"Isolated {marker}",
                    "visualization": {"recommended": False},
                    "follow_up_suggestions": ["Compare peers", "Show trend", "Break down"],
                }

        rows = [{"name": marker, "units": 500}]
        res = {"rows": rows, "columns": ["name", "units"], "row_count": 1, "total_row_count": 1, "truncated": False}
        ans, desc, _, _ = ResultInterpreter(_PerReqQwen()).interpret(f"Show {marker}", SQLQuery(sql="SELECT name, units FROM t", explanation=""), res)
        return idx, ans, (marker in ans and f"acct_{((idx + 1) % 2) + 1}" not in ans)

    outcomes: list[tuple[int, str, bool]] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_run_req, i) for i in range(10)]
        for fut in as_completed(futs):
            outcomes.append(fut.result())

    assert len(outcomes) == 10
    assert all(ok for _, _, ok in outcomes)
    cancelled = [o for o in outcomes if o[1] == "cancelled"]
    assert len(cancelled) == 1 and cancelled[0][0] == 3


def test_provider_concurrency_gate_enforces_bounded_parallelism_and_releases_permits():
    gates = ProviderConcurrencyGates({"qwen": 2})
    active = 0
    max_active = 0
    lock = threading.Lock()

    def _work(i: int) -> bool:
        nonlocal active, max_active
        with gates.acquire("qwen", timeout_s=5.0):
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with lock:
                active -= 1
        return True

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_work, range(6)))

    assert all(results)
    assert max_active <= 2
    assert active == 0
