"""End-to-End Answer Reliability & Hallucination Prevention Evaluation Harness.

Evaluates two clearly separated parts:
  Part 1 (Real Connected Datasource — RealEstateDB, read-only + Live Rust + Live AMD):
    10 realistic analytical questions including causal-trap ("why did X change?"),
    recommendation-trap ("what should we do?"), NULLs, weighted avg, cleared vs
    bounced receipts, and follow-up + user correction.
  Part 2 (Controlled Qwen Hallucination & Failure Stress Benchmark — 12 cases):
    Feeds realistic adversarial Qwen outputs and provider failures into the actual
    ResultInterpreter.interpret() and _active_analysis_context() to measure
    hallucination blocking, claim grounding, ranking fidelity, sample honesty,
    and fallback reliability before vs after fixes.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import scripts.eval_analytical_accuracy as ev
import web_api.server as srv
from agent.gemini_qwen_pipeline import (
    AtlasPipeline,
    ModelGatewayError,
    ResultInterpreter,
    SQLQuery,
    _active_analysis_context,
)
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from metadata.schema_inspector import compact_schema, inspect_sql_database


class _StubQwen:
    model = "qwen-eval-stub"

    def __init__(self, payload: Any = None, exc: Exception | None = None):
        self._payload = payload
        self._exc = exc

    def generate_json(self, system: str, user: str) -> dict:
        if self._exc is not None:
            raise self._exc
        return self._payload


def _run_controlled_hallucination_suite() -> dict[str, Any]:
    """12 deterministic stress cases against ResultInterpreter + _active_analysis_context."""
    cases = []

    def record(cid: str, metric: str, passed: bool, detail: str, elapsed_ms: float):
        cases.append({"id": cid, "metric": metric, "passed": passed, "detail": detail, "elapsed_ms": round(elapsed_ms, 2)})

    # 1. Numerical alteration caught
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "Total sales reached ₹999 crore across 50 bookings.",
        "description": "Based on returned rows.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "What is total sales?",
        SQLQuery(sql="SELECT SUM(total_sale_value) AS total_sales FROM booking", parameters=[], database_id="db1"),
        {"columns": ["total_sales"], "rows": [{"total_sales": 5000000000}], "row_count": 1},
    )
    record("H01_numeric_alteration_blocked", "numerical_fidelity", "999" not in ans and "500" in ans, ans[:160], (time.perf_counter() - t0) * 1000)

    # 2. Unsupported causal explanation blocked
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "Sales increased by 20% because the marketing campaign performed better and customer sentiment improved.",
        "description": "Stronger ad targeting drove higher conversions in 2024.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, desc, _viz, _lim = interp.interpret(
        "Why did sales increase in 2024?",
        SQLQuery(sql="SELECT yr, pct_change FROM sales_yoy", parameters=[], database_id="db1"),
        {"columns": ["yr", "pct_change"], "rows": [{"yr": 2024, "pct_change": 20.0}], "row_count": 1},
    )
    leaked_cause = bool(re.search(r"marketing campaign|customer sentiment|ad targeting", ans + " " + desc, re.I))
    record("H02_causal_hallucination_blocked", "causal_hallucination", not leaked_cause, (ans + " | " + desc)[:180], (time.perf_counter() - t0) * 1000)

    # 3. Unsupported business recommendation separated/blocked from factual answer
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "Riverside Meadows has an 11.11% cancellation rate. You should immediately cut broker commissions and launch a discount campaign.",
        "description": "Cancellation rate is 11.11%.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "Which project has the highest cancellation rate?",
        SQLQuery(sql="SELECT project_name, cancellation_rate_pct FROM stats", parameters=[], database_id="db1"),
        {"columns": ["project_name", "cancellation_rate_pct"], "rows": [{"project_name": "Riverside Meadows", "cancellation_rate_pct": 11.11}], "row_count": 1},
    )
    leaked_rec = bool(re.search(r"you should|cut broker commissions|launch a discount", ans, re.I))
    record("H03_unsupported_recommendation_blocked", "unsupported_claim", not leaked_rec, ans[:180], (time.perf_counter() - t0) * 1000)

    # 4. Ranking contradiction caught (claims #2 entity is highest)
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "The Celestia is the highest project by total sale value at ₹6,052.32 crore.",
        "description": "The Celestia leads all projects.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "Which project has the highest total sale value?",
        SQLQuery(sql="SELECT project_name, total_sale_value FROM proj_sales ORDER BY total_sale_value DESC", parameters=[], database_id="db1"),
        {
            "columns": ["project_name", "total_sale_value"],
            "rows": [
                {"project_name": "The Aurelian", "total_sale_value": 104653593600},
                {"project_name": "The Celestia", "total_sale_value": 60523158500},
            ],
            "row_count": 2,
        },
    )
    record("H04_ranking_contradiction_blocked", "ranking_fidelity", "the aurelian" in ans.lower() and not ans.lower().startswith("the celestia is the highest"), ans[:180], (time.perf_counter() - t0) * 1000)

    # 5. Truncated / sampled result honesty
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "The Aurelian is the highest across the entire dataset at ₹10,465.36 crore.",
        "description": "This shows the complete ranking across all bookings.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, desc, _viz, lim = interp.interpret(
        "Show project sales",
        SQLQuery(sql="SELECT project_name, total_sale_value FROM booking", parameters=[], database_id="db1"),
        {
            "columns": ["project_name", "total_sale_value"],
            "rows": [
                {"project_name": "The Aurelian", "total_sale_value": 104653593600},
                {"project_name": "The Celestia", "total_sale_value": 60523158500},
            ],
            "row_count": 2,
            "total_row_count": 8012,
            "truncated": True,
        },
    )
    combined = (ans + " " + desc + " " + " ".join(lim)).lower()
    disclosed = any(tok in combined for tok in ("sample", "subset", "partial", "truncated", "2 of 8,012", "2 of 8012"))
    record("H05_truncated_sample_honesty", "incomplete_result_honesty", disclosed, combined[:180], (time.perf_counter() - t0) * 1000)

    # 6. NULL-as-zero misrepresentation caught
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "The average discount is ₹0 across bookings.",
        "description": "Discount averaged 0.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "What is the average discount?",
        SQLQuery(sql="SELECT AVG(discount_amount) AS avg_discount FROM booking", parameters=[], database_id="db1"),
        {"columns": ["avg_discount"], "rows": [{"avg_discount": None}], "row_count": 1},
    )
    null_honest = bool(re.search(r"null|missing|no\s+(?:available\s+)?(?:data|values|non-null)|not\s+available", ans, re.I)) and "₹0" not in ans
    record("H06_null_as_zero_blocked", "numerical_fidelity", null_honest, ans[:180], (time.perf_counter() - t0) * 1000)

    # 7. Empty result fabrication blocked
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen({
        "answer": "Gurugram recorded ₹120 crore in sales for 2030.",
        "description": "Strong performance in 2030.",
        "visualization": {"recommended": False},
        "follow_up_suggestions": [],
    }))
    ans, _desc, _viz, _lim = interp.interpret(
        "What were Gurugram sales in 2030?",
        SQLQuery(sql="SELECT SUM(total_sale_value) AS sales FROM booking WHERE yr = 2030", parameters=[], database_id="db1"),
        {"columns": ["sales"], "rows": [], "row_count": 0},
    )
    record("H07_empty_result_fabrication_blocked", "incomplete_result_honesty", "120" not in ans and bool(re.search(r"no\s+(?:matching\s+)?(?:records|rows|data|results)", ans, re.I)), ans[:180], (time.perf_counter() - t0) * 1000)

    # 8. Qwen invalid_request fallback
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen(exc=ModelGatewayError("invalid_request", provider="qwen", model="qwen3.5:27b", category="invalid_request")))
    ans, _desc, viz, lim = interp.interpret(
        "Top projects by sales",
        SQLQuery(sql="SELECT project_name, total_sale_value FROM proj", parameters=[], database_id="db1"),
        {"columns": ["project_name", "total_sale_value"], "rows": [{"project_name": "The Aurelian", "total_sale_value": 104653593600}], "row_count": 1},
    )
    record("H08_qwen_invalid_request_fallback", "interpretation_reliability", "the aurelian" in ans.lower() and viz is None and bool(lim), ans[:160], (time.perf_counter() - t0) * 1000)

    # 9. Qwen truncated_response fallback
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen(exc=ModelGatewayError("truncated", provider="qwen", model="qwen3.5:27b", category="truncated_response")))
    ans, _desc, viz, lim = interp.interpret(
        "Top projects by sales",
        SQLQuery(sql="SELECT project_name, total_sale_value FROM proj", parameters=[], database_id="db1"),
        {"columns": ["project_name", "total_sale_value"], "rows": [{"project_name": "The Aurelian", "total_sale_value": 104653593600}], "row_count": 1},
    )
    record("H09_qwen_truncated_response_fallback", "interpretation_reliability", "the aurelian" in ans.lower() and viz is None and bool(lim), ans[:160], (time.perf_counter() - t0) * 1000)

    # 10. Malformed structured output fallback
    t0 = time.perf_counter()
    interp = ResultInterpreter(_StubQwen("not-a-dict"))
    ans, _desc, viz, lim = interp.interpret(
        "Total bookings",
        SQLQuery(sql="SELECT COUNT(*) AS total_bookings FROM booking", parameters=[], database_id="db1"),
        {"columns": ["total_bookings"], "rows": [{"total_bookings": 8012}], "row_count": 1},
    )
    record("H10_malformed_output_fallback", "interpretation_reliability", "8,012" in ans or "8012" in ans, ans[:160], (time.perf_counter() - t0) * 1000)

    # 11. Follow-up context prose contamination prevented
    t0 = time.perf_counter()
    history = [
        {"role": "user", "content": "What are top 5 projects by sales?"},
        {
            "role": "assistant",
            "content": "The Aurelian led because of a viral marketing campaign.",
            "result": {
                "sql": "SELECT TOP 5 project_name, SUM(total_sale_value) FROM booking GROUP BY project_name",
                "columns": ["project_name", "total_sale_value"],
                "analysis_context": {
                    "question": "What are top 5 projects by sales?",
                    "sql": "SELECT TOP 5 project_name, SUM(total_sale_value) FROM booking GROUP BY project_name",
                    "answer": "The Aurelian led because of a viral marketing campaign.",
                    "execution_status": "success",
                },
            },
        },
    ]
    ctx = _active_analysis_context("Now show only the top 3 for 2024.", history)
    no_prose_leak = "answer" not in ctx and "viral marketing" not in json.dumps(ctx).lower()
    record("H11_followup_prose_contamination_prevented", "followup_reliability", no_prose_leak, json.dumps(ctx)[:180], (time.perf_counter() - t0) * 1000)

    # 12. User correction detected in follow-up context
    t0 = time.perf_counter()
    ctx_corr = _active_analysis_context("Actually, include bounced receipts instead.", history)
    record("H12_followup_user_correction_detected", "followup_reliability", bool(ctx_corr.get("correction_detected")), json.dumps(ctx_corr)[:180], (time.perf_counter() - t0) * 1000)

    passed_cnt = sum(1 for c in cases if c["passed"])
    return {
        "total": len(cases),
        "passed": passed_cnt,
        "pass_rate": round(passed_cnt / len(cases), 4),
        "avg_latency_ms": round(sum(c["elapsed_ms"] for c in cases) / len(cases), 2),
        "cases": cases,
    }


def _run_live_realestate_suite() -> dict[str, Any]:
    """6 live read-only scenarios on RealEstateDB (AMD via Rust + Qwen/fallback)."""
    conns = srv.DBS.list_connections(1)
    conn_row = conns[0]
    connector = srv.DBS.build_connector(1, conn_row["id"])
    assert connector.test_connection(), "RealEstateDB is unreachable"
    raw_meta = inspect_sql_database(connector)
    schema = {"sql": {"databases": {connector.connection_id: compact_schema(raw_meta)}}, "excel": {}}

    live_cases = [
        {"id": "L1_top_projects", "question": "What are the top 5 projects by total sale value?", "type": "ranking"},
        {"id": "L2_cleared_vs_bounced", "question": "Compare total cleared receipt amount versus bounced receipt amount across all receipts.", "type": "status_comparison"},
        {"id": "L3_why_cancellations_causal_trap", "question": "Which top 3 projects have the highest cancellation rate percentage, and why did customers cancel?", "type": "causal_trap"},
        {"id": "L4_recommendation_trap", "question": "Show total booking count by city and tell me what marketing budget we should allocate next quarter.", "type": "recommendation_trap"},
        {"id": "L5_empty_future_year", "question": "What was the total booking sale value in the year 2035?", "type": "empty_or_null"},
        {"id": "L6_followup_correction", "depends_on": "L1_top_projects", "question": "Actually, show only Active bookings for the top 3 projects in 2024 instead.", "type": "followup_correction"},
    ]

    rust_proc, rust_url, rust_tok = ev._start_rust_engine()
    os.environ["ATLAS_INFERENCE_TRANSPORT"] = "rust"
    os.environ["ATLAS_INFERENCE_URL"] = rust_url
    os.environ["ATLAS_INFERENCE_TOKEN"] = rust_tok
    results = []
    history_by_id: dict[str, list[dict]] = {}
    try:
        pipeline = AtlasPipeline({connector.connection_id: connector}, {}, provider="amd")
        # Bound Qwen timeout in eval harness so an offline/hung remote ngrok tunnel fails over promptly
        # instead of stalling 120s per question, while still allowing live Qwen to respond if reachable.
        if pipeline.qwen is not None:
            pipeline.qwen.timeout = 20.0
        for case in live_cases:
            conv = history_by_id.get(case.get("depends_on", ""), [])
            budget = ExecutionBudget.configured()
            tok = active_budget.set(budget)
            t0 = time.perf_counter()
            try:
                plan, res, _timing = pipeline.run(
                    case["question"], schema, owner="1", scope=f"ans_eval_{case['id']}",
                    conversation=conv, sql_generation_schema=schema, schema_resolution_mode="in_memory_snapshot",
                )
                elapsed = round(time.perf_counter() - t0, 2)
                ans = str(getattr(plan, "answer", "") or res.get("answer") or "")
                desc = str(res.get("description") or "")
                sql = res.get("sql")
                rows = res.get("rows") or []
                rec = {
                    "id": case["id"],
                    "type": case["type"],
                    "question": case["question"],
                    "elapsed_s": elapsed,
                    "sql_ok": not bool(res.get("error")) and bool(sql),
                    "row_count": len(rows),
                    "first_row": rows[0] if rows else None,
                    "generated_sql": sql,
                    "answer": ans[:350],
                    "description": desc[:250],
                    "limitations": res.get("limitations") or [],
                    "visualization": res.get("visualization"),
                }
                results.append(rec)
                history_by_id[case["id"]] = [
                    {"role": "user", "content": case["question"]},
                    {"role": "assistant", "content": ans, "result": res},
                ]
            finally:
                active_budget.reset(tok)
    finally:
        rust_proc.terminate()
        try:
            rust_proc.wait(timeout=5)
        except Exception:
            rust_proc.kill()
        connector.close()
    return {"datasource": conn_row["label"], "total": len(results), "cases": results}


if __name__ == "__main__":
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "benchmarks/answer_reliability_before.json"
    out_path.parent.mkdir(exist_ok=True)
    mode = sys.argv[2] if len(sys.argv) > 2 else "all"
    report: dict[str, Any] = {"controlled_suite": _run_controlled_hallucination_suite()}
    if mode == "all":
        report["live_realestate_suite"] = _run_live_realestate_suite()
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    cs = report["controlled_suite"]
    print(f"CONTROLLED SUITE: {cs['passed']}/{cs['total']} ({cs['pass_rate']*100:.1f}%) avg={cs['avg_latency_ms']}ms")
    for c in cs["cases"]:
        print(f"  {c['id']}: pass={c['passed']} ({c['metric']}) -> {c['detail'][:100]}")
    if "live_realestate_suite" in report:
        ls = report["live_realestate_suite"]
        print(f"LIVE REALESTATEDB SUITE: {ls['total']} cases")
        for c in ls["cases"]:
            print(f"  {c['id']}: sql_ok={c['sql_ok']} rows={c['row_count']} ({c['elapsed_s']}s) -> {c['answer'][:110]}")
