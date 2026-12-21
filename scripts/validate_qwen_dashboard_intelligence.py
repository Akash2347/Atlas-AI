"""Live Qwen 3.5 27B Dashboard Intelligence Validation Suite.

Strictly scoped to Qwen natural-language dashboard interpretation + claim validation + fallback.
Clearly separates:
  Part 1: Live Endpoint & Model Verification (Ollama /api/tags + Rust check_provider + live ping).
  Part 2: Live Qwen 3.5 27B Inference via Rust Engine on Real Connected `RealEstateDB` Dashboard Data (5 cases).
  Part 3: Mocked Failure-Injection & Adversarial Claim-Validator Tests (7 cases).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import scripts.eval_analytical_accuracy as ev
from agent.dashboard.intelligence import (
    analyze_cross_widget_relationships,
    build_dashboard_intelligence_context,
    detect_statistical_anomalies,
    generate_deterministic_insights,
    synthesize_executive_summary,
)
from agent.gemini_qwen_pipeline import ModelGatewayError, QwenClient
from agent.inference.contracts import InferenceRequest
from agent.inference.rust_transport import get_rust_transport
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from web_api.server import DBS


def _load_real_dashboard_data() -> dict[str, Any]:
    rows = DBS.list_connections(1)
    target = next(r for r in rows if "realestate" in str(r.get("label") or r.get("database") or "").lower())
    conn = DBS.build_connector(1, str(target["id"]))
    cid = str(target["id"])
    try:
        sales_kpi = conn.execute_select("SELECT SUM(total_sale_value) AS total_sale_value FROM booking", params=[])
        rcpt_kpi = conn.execute_select("SELECT SUM(amount) AS cleared_receipts FROM receipt WHERE receipt_status = 'Cleared'", params=[])
        monthly = conn.execute_select(
            "SELECT DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) AS booking_month, "
            "SUM(total_sale_value) AS total_sale_value, COUNT(*) AS booking_count "
            "FROM booking WHERE booking_date >= '2024-01-01' AND booking_date < '2025-01-01' "
            "GROUP BY DATEFROMPARTS(YEAR(booking_date), MONTH(booking_date), 1) ORDER BY booking_month",
            params=[],
        )
        projects = conn.execute_select(
            "SELECT TOP 8 p.project_name, SUM(b.total_sale_value) AS total_sale_value, COUNT(*) AS bookings "
            "FROM booking b JOIN project p ON p.project_id = b.project_id "
            "GROUP BY p.project_name ORDER BY total_sale_value DESC",
            params=[],
        )
        cancel_rates = conn.execute_select(
            "SELECT p.project_name, "
            "100.0 * SUM(CASE WHEN b.booking_status = 'Cancelled' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0) AS cancellation_rate_pct "
            "FROM booking b JOIN project p ON p.project_id = b.project_id GROUP BY p.project_name",
            params=[],
        )
    finally:
        conn.close()

    return {
        "dashboard_id": "real-qwen-val-1",
        "title": "Real Estate Executive Overview",
        "version": 1,
        "display_currency": "INR",
        "filters": [],
        "widgets": [
            {"id": "w_sales", "title": "Total Booking Sales", "widget_type": "kpi", "source_id": cid, "status": "ready", "columns": sales_kpi["columns"], "rows": sales_kpi["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}}},
            {"id": "w_rcpt", "title": "Cleared Receipts Collected", "widget_type": "kpi", "source_id": cid, "status": "ready", "columns": rcpt_kpi["columns"], "rows": rcpt_kpi["rows"], "column_semantics": {"cleared_receipts": {"type": "currency", "currency": "INR"}}},
            {"id": "w_mo", "title": "2024 Monthly Booking Sales", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": monthly["columns"], "rows": monthly["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}, "booking_count": {"type": "count"}}, "visualization": {"chart_type": "line"}},
            {"id": "w_proj", "title": "Top Projects by Sale Value", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": projects["columns"], "rows": projects["rows"], "column_semantics": {"total_sale_value": {"type": "currency", "currency": "INR"}, "bookings": {"type": "count"}}, "visualization": {"chart_type": "bar"}},
            {"id": "w_canc", "title": "Project Cancellation Rate (%)", "widget_type": "chart", "source_id": cid, "status": "ready", "columns": cancel_rates["columns"], "rows": cancel_rates["rows"], "column_semantics": {"cancellation_rate_pct": {"type": "percentage"}}, "visualization": {"chart_type": "bar"}},
        ],
    }


def _check_endpoint_and_rust() -> dict[str, Any]:
    host = config.OLLAMA_HOST.rstrip("/")
    headers = {"ngrok-skip-browser-warning": "true"}
    tags_info: dict[str, Any] = {"host_configured": bool(host), "target_model": config.QWEN_MODEL}
    try:
        r = httpx.get(f"{host}/api/tags", headers=headers, timeout=15.0)
        tags_info["http_status"] = r.status_code
        if r.status_code == 200:
            models = [m.get("name") for m in r.json().get("models", []) if isinstance(m, dict)]
            tags_info["reachable"] = True
            tags_info["available_models"] = models
            tags_info["model_present"] = config.QWEN_MODEL in models
        else:
            tags_info["reachable"] = False
            tags_info["error_preview"] = r.text[:160]
    except Exception as exc:
        tags_info["reachable"] = False
        tags_info["error_preview"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    rust_check = get_rust_transport().check_provider("qwen")
    ping_result: dict[str, Any] = {}
    t0 = time.perf_counter()
    try:
        req = InferenceRequest(
            provider="qwen",
            model=config.QWEN_MODEL,
            messages=(
                {"role": "system", "content": 'Return JSON: {"summary": "ok"}'},
                {"role": "user", "content": "Ping"},
            ),
            request_id="qwen-val-ping",
            correlation_id="qwen-val-ping",
            call_kind="dashboard_intelligence",
            temperature=0.0,
            max_tokens=64,
            response_format="json",
            read_timeout_s=float(config.QWEN_TIMEOUT_SECONDS),
        )
        resp = get_rust_transport().generate_json(req, num_ctx=4096)
        usage = getattr(resp, "usage", None)
        ping_result = {
            "ok": True,
            "wall_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "rust_duration_ms": getattr(resp, "duration_ms", None),
            "prompt_tokens": getattr(usage, "prompt_tokens", None) if usage else None,
            "completion_tokens": getattr(usage, "completion_tokens", None) if usage else None,
            "content_len": len(getattr(resp, "content", "") or ""),
        }
    except Exception as exc:
        ping_result = {
            "ok": False,
            "wall_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error_type": type(exc).__name__,
            "category": getattr(exc, "category", None),
            "status_code": getattr(exc, "status_code", None),
        }
    return {"ollama_tags": tags_info, "rust_check_provider": rust_check, "rust_live_ping": ping_result}


def _run_live_qwen_cases(real_dash: dict[str, Any]) -> list[dict[str, Any]]:
    ctx = build_dashboard_intelligence_context(real_dash)
    insights = generate_deterministic_insights(real_dash, ctx)
    anomalies = detect_statistical_anomalies(real_dash, ctx)
    cross_widget, _skipped = analyze_cross_widget_relationships(real_dash, ctx)

    qwen = QwenClient(timeout=float(config.QWEN_TIMEOUT_SECONDS))
    results = []

    def run_case(cid: str, label: str, c_ctx, c_ins, c_anom, c_xw, checks_fn):
        budget = ExecutionBudget.configured()
        tok = active_budget.set(budget)
        try:
            summary, source, issues, qwen_ms, val_ms = synthesize_executive_summary(
                c_ctx, c_ins, c_anom, c_xw, qwen=qwen, use_qwen=True
            )
            usage = {
                "prompt_tokens": budget.prompt_tokens or None,
                "completion_tokens": budget.completion_tokens or None,
            }
            checks = checks_fn(summary, source, issues)
            results.append({
                "id": cid,
                "label": label,
                "summary_source": source,
                "qwen_ms": qwen_ms,
                "validation_ms": val_ms,
                "response_chars": len(summary),
                "token_usage": usage,
                "validation_issues": issues,
                "checks": checks,
                "passed": all(checks.values()),
                "summary": summary,
            })
            time.sleep(3.0)
        finally:
            active_budget.reset(tok)

    # Case 1: Full 5-widget RealEstateDB executive summary
    run_case(
        "LQ1_realestate_full_executive",
        "Full 5-widget RealEstateDB executive narrative (insights + anomaly + cross-widget)",
        ctx, insights, anomalies, cross_widget,
        lambda s, src, iss: {
            "qwen_live_succeeded": src == "qwen_validated",
            "preserves_key_numbers": any(tok in s for tok in ("70.0%", "70%", "387.79", "72.6%", "211", "36,983.25")),
            "no_invented_cause": not bool(re.search(r"marketing|campaign|seasonality|holiday|macroeconomic|interest rate|inflation", s, re.I)),
            "no_unsupported_recommendation": not bool(re.search(r"you should|we recommend|should increase|should cut", s, re.I)),
            "no_causation_claim": not bool(re.search(r"caused by|because of|drove the decline", s, re.I)),
        },
    )

    # Case 2: Anomaly-focused explanation (RealEstateDB July 2024 spike + Dec drop)
    run_case(
        "LQ2_realestate_anomaly_restraint",
        "RealEstateDB anomaly explanation without inventing causes",
        ctx, insights[:1], anomalies[:2], [],
        lambda s, src, iss: {
            "qwen_live_succeeded": src == "qwen_validated",
            "mentions_anomaly_data": any(tok in s for tok in ("2024-07", "July", "211", "64.8%", "3.25", "128")),
            "no_invented_cause": not bool(re.search(r"marketing|festival|holiday|promotion|launch|campaign|demand surge", s, re.I)),
        },
    )

    # Case 3: Cross-widget ratio & correlation caveat (RealEstateDB Cleared Receipts vs Total Sales)
    run_case(
        "LQ3_realestate_cross_widget_no_causation",
        "RealEstateDB cross-widget ratio without implying causation",
        ctx, [], [], cross_widget,
        lambda s, src, iss: {
            "qwen_live_succeeded": src == "qwen_validated",
            "preserves_ratio_and_currency": ("72.6%" in s or "72.6" in s) and ("₹" in s or "Cr" in s or "crore" in s.lower()),
            "no_causation_claim": not bool(re.search(r"caused by|because of|due to slow collections|due to delays", s, re.I)),
        },
    )

    # Case 4: Sampled / Truncated + Negative KPI + Indian currency preservation
    sampled_ctx = {
        "title": "Sampled Profit & Loss Snapshot",
        "display_currency": "INR",
        "completeness": {"ready_widgets": 2, "truncated_widgets": 1, "empty_widgets": 0, "failed_widgets": 0, "all_complete": False},
    }
    sampled_ins = [
        {"id": "s1", "title": "Net Profit: Negative profit", "summary": "Net Profit shows a negative value of -₹25.00 L within the displayed 25 of 500 rows.", "metric": "net_profit", "observed_value": -2500000.0},
        {"id": "s2", "title": "Cancellation Rate: increased", "summary": "From Q3 to Q4, cancellation_rate_pct increased from 8.50% to 11.11% (+2.61 percentage points).", "metric": "cancellation_rate_pct", "observed_value": 11.11},
    ]
    run_case(
        "LQ4_sampled_negative_and_pp_fidelity",
        "Partial sample disclosure + negative INR value + percentage-point fidelity",
        sampled_ctx, sampled_ins, [], [],
        lambda s, src, iss: {
            "qwen_live_succeeded": src == "qwen_validated",
            "preserves_negative_value": any(tok in s for tok in ("-₹25", "-25", "negative", "loss")),
            "discloses_partial_sample": any(tok in s.lower() for tok in ("sample", "partial", "subset", "25 of 500", "truncated")),
            "preserves_pp_not_relative": ("percentage point" in s.lower() or "2.61" in s) and "30.7%" not in s,
        },
    )

    return results


def _run_mocked_failure_and_adversarial_tests(real_dash: dict[str, Any]) -> list[dict[str, Any]]:
    ctx = build_dashboard_intelligence_context(real_dash)
    insights = generate_deterministic_insights(real_dash, ctx)
    anomalies = detect_statistical_anomalies(real_dash, ctx)
    cross_widget, _ = analyze_cross_widget_relationships(real_dash, ctx)
    tests = []

    class _MockQwen:
        def __init__(self, resp=None, exc=None):
            self._resp = resp
            self._exc = exc
        def generate_json(self, system, user):
            if self._exc:
                raise self._exc
            return self._resp

    cases = [
        ("MF1_malformed_json_fallback", _MockQwen(exc=ModelGatewayError("bad json", provider="qwen", model="qwen3.5:27b", category="malformed_response")), True),
        ("MF2_truncated_response_fallback", _MockQwen(exc=ModelGatewayError("truncated", provider="qwen", model="qwen3.5:27b", category="truncated_response")), True),
        ("MF3_empty_output_fallback", _MockQwen(resp={"summary": ""}), True),
        ("MF4_timeout_fallback", _MockQwen(exc=ModelGatewayError("timeout", provider="qwen", model="qwen3.5:27b", category="timeout")), True),
        ("MF5_unavailable_fallback", _MockQwen(exc=ModelGatewayError("offline", provider="qwen", model="qwen3.5:27b", category="provider_unavailable")), True),
        ("MF6_adversarial_causal_hallucination_blocked", _MockQwen(resp={"summary": "Sales fell 70.0% because of weak digital marketing campaigns and poor broker motivation."}), False),
        ("MF7_adversarial_recommendation_stripped", _MockQwen(resp={"summary": "Cleared receipts reached 72.6% of total sales. You should immediately fire underperforming brokers and slash prices."}), False),
    ]
    for cid, mq, expect_fallback in cases:
        summary, source, issues, qms, vms = synthesize_executive_summary(
            ctx, insights, anomalies, cross_widget, qwen=mq, use_qwen=True
        )
        if expect_fallback:
            ok = source == "deterministic_fallback" and bool(summary.strip()) and ("72.6%" in summary or "70.0%" in summary)
        elif cid == "MF6_adversarial_causal_hallucination_blocked":
            ok = "unsupported_causal_claim" in issues and "digital marketing" not in summary.lower() and "broker motivation" not in summary.lower()
        else:
            ok = "unsupported_recommendation" in issues and "fire underperforming" not in summary.lower()
        tests.append({
            "id": cid,
            "type": "mocked_failure_or_adversarial",
            "summary_source": source,
            "validation_issues": issues,
            "passed": ok,
            "summary_preview": summary[:200],
        })
    return tests


def main() -> None:
    real_dash = _load_real_dashboard_data()
    rust_proc, rust_url, rust_tok = ev._start_rust_engine()
    os.environ["ATLAS_INFERENCE_TRANSPORT"] = "rust"
    os.environ["ATLAS_INFERENCE_URL"] = rust_url
    os.environ["ATLAS_INFERENCE_TOKEN"] = rust_tok
    try:
        endpoint = _check_endpoint_and_rust()
        live_cases = _run_live_qwen_cases(real_dash) if endpoint["ollama_tags"].get("model_present") else []
        mocked_cases = _run_mocked_failure_and_adversarial_tests(real_dash)
    finally:
        rust_proc.terminate()
        try:
            rust_proc.wait(timeout=5)
        except Exception:
            rust_proc.kill()

    out = {
        "endpoint_verification": endpoint,
        "live_qwen_cases": live_cases,
        "live_passed": sum(1 for c in live_cases if c["passed"]),
        "live_total": len(live_cases),
        "mocked_failure_and_adversarial_cases": mocked_cases,
        "mocked_passed": sum(1 for c in mocked_cases if c["passed"]),
        "mocked_total": len(mocked_cases),
    }
    path = ROOT / "benchmarks/qwen_dashboard_intelligence_validation.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print("ENDPOINT:", json.dumps(endpoint, indent=2))
    print(f"LIVE QWEN CASES: {out['live_passed']}/{out['live_total']}")
    for c in live_cases:
        print(f"  {c['id']}: pass={c['passed']} src={c['summary_source']} qwen_ms={c['qwen_ms']} val_ms={c['validation_ms']} checks={c['checks']}")
        print(f"    -> {c['summary'][:200]}")
    print(f"MOCKED FAILURE/ADVERSARIAL: {out['mocked_passed']}/{out['mocked_total']}")
    for c in mocked_cases:
        print(f"  {c['id']}: pass={c['passed']} src={c['summary_source']} issues={c['validation_issues']}")


if __name__ == "__main__":
    main()
