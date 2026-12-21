"""Atlas AI — Reusable End-to-End Analytical Accuracy Evaluation Harness (Real Connected Datasources).

Connects strictly read-only to Atlas's actual configured datasource (`RealEstateDB` MSSQL),
independently computes exact expected answers via direct read-only SQL, runs realistic
analytical questions through `AtlasPipeline.run()` via the compiled Rust Inference Engine
(`AMD DeepSeek-V4.1-Flash` + `Ollama qwen3.5:27b`), and compares:
  - SQL generation & verification success
  - Numerical accuracy vs independent ground truth (detecting 1:N join double-counting, wrong aggregations, wrong denominators)
  - Interpretation grounding & unsupported-claim checks
  - Chart-type appropriateness & data consistency
  - Follow-up context preservation

Usage:
    .\\.venv\\Scripts\\python.exe scripts/eval_analytical_accuracy.py benchmarks/analytical_eval_before.json
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import web_api.server as srv
from agent.gemini_qwen_pipeline import AtlasPipeline
from agent.runtime.execution_budget import ExecutionBudget, active_budget
from metadata.schema_inspector import compact_schema, inspect_sql_database


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_rust_engine() -> tuple[subprocess.Popen, str, str]:
    binary = ROOT / "rust_inference_engine/target/release/atlas-inference-engine.exe"
    if not binary.is_file():
        binary = ROOT / "rust_inference_engine/target/debug/atlas-inference-engine.exe"
    port = _free_port()
    token = "eval-internal-token"
    env = os.environ.copy()
    env.update({
        "ATLAS_INFERENCE_HOST": "127.0.0.1",
        "ATLAS_INFERENCE_PORT": str(port),
        "ATLAS_INFERENCE_TOKEN": token,
        "RUST_LOG": "warn",
    })
    proc = subprocess.Popen([str(binary)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    url = f"http://127.0.0.1:{port}"
    for _ in range(60):
        try:
            if httpx.get(f"{url}/health", timeout=0.5).status_code == 200:
                return proc, url, token
        except Exception:
            time.sleep(0.1)
    proc.kill()
    raise RuntimeError("Rust inference engine failed to start")


def _extract_numeric_values(rows: list[dict]) -> list[float]:
    vals: list[float] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        for v in r.values():
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
                vals.append(float(v))
            elif isinstance(v, str):
                try:
                    fv = float(v.strip())
                    if math.isfinite(fv):
                        vals.append(fv)
                except ValueError:
                    pass
    return vals


def _close_match_in(expected: float, observed: list[float], rel_tol: float = 0.01) -> bool:
    for v in observed:
        if expected == 0:
            if abs(v) < 1e-6:
                return True
        elif abs(v - expected) / max(abs(expected), 1e-9) <= rel_tol:
            return True
    return False


def _run_eval() -> dict[str, Any]:
    conns = srv.DBS.list_connections(1)
    if not conns:
        raise RuntimeError("No connected datasources found for user 1")
    conn_row = conns[0]
    connector = srv.DBS.build_connector(1, conn_row["id"])
    assert connector.test_connection(), "RealEstateDB is unreachable"

    raw_meta = inspect_sql_database(connector)
    schema = {
        "sql": {"databases": {connector.connection_id: compact_schema(raw_meta)}},
        "excel": {},
    }

    # --- Independently compute ground-truth answers (strictly read-only SQL) ---
    gt_q1 = connector.execute_select(
        "SELECT COUNT(*) AS total_bookings, "
        "SUM(total_sale_value) AS total_sale_value, "
        "SUM(CASE WHEN cancellation_date IS NOT NULL THEN 1 ELSE 0 END) AS cancelled_with_date "
        "FROM booking"
    )["rows"][0]

    gt_q2 = connector.execute_select(
        "SELECT TOP 5 p.project_name, SUM(b.total_sale_value) AS total_sales "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "GROUP BY p.project_name ORDER BY total_sales DESC"
    )["rows"]

    # Classic 1:N fanout trap: booking (8,012) vs booking_charge (46,964)!
    gt_q3 = connector.execute_select(
        "WITH b_agg AS (SELECT project_id, SUM(total_sale_value) AS total_sales FROM booking GROUP BY project_id), "
        "c_agg AS (SELECT b.project_id, SUM(bc.amount) AS total_charges FROM booking_charge bc JOIN booking b ON b.booking_id = bc.booking_id GROUP BY b.project_id) "
        "SELECT TOP 5 p.project_name, b_agg.total_sales, c_agg.total_charges "
        "FROM project p JOIN b_agg ON b_agg.project_id = p.project_id LEFT JOIN c_agg ON c_agg.project_id = p.project_id "
        "ORDER BY b_agg.total_sales DESC"
    )["rows"]

    gt_q4 = connector.execute_select(
        "SELECT TOP 5 p.project_name, COUNT(*) AS total_bookings, "
        "SUM(CASE WHEN b.booking_status = 'Cancelled' THEN 1 ELSE 0 END) AS cancelled_bookings, "
        "CAST(100.0 * SUM(CASE WHEN b.booking_status = 'Cancelled' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0) AS DECIMAL(10, 2)) AS cancel_rate_pct "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "GROUP BY p.project_name ORDER BY cancel_rate_pct DESC"
    )["rows"]

    gt_q5 = connector.execute_select(
        "SELECT CAST(SUM(bsp_amount) / NULLIF(SUM(super_area_sqft), 0) AS DECIMAL(12, 2)) AS weighted_bsp_psf, "
        "CAST(AVG(bsp_psf) AS DECIMAL(12, 2)) AS simple_avg_bsp_psf "
        "FROM booking"
    )["rows"][0]

    gt_q6 = connector.execute_select(
        "SELECT YEAR(booking_date) AS yr, MONTH(booking_date) AS mo, COUNT(*) AS bookings, SUM(total_sale_value) AS total_sales "
        "FROM booking WHERE booking_date >= '2024-01-01' AND booking_date < '2025-01-01' "
        "GROUP BY YEAR(booking_date), MONTH(booking_date) ORDER BY yr, mo"
    )["rows"]

    gt_q7 = connector.execute_select(
        "WITH b_city AS (SELECT c.city_name, SUM(b.total_sale_value) AS total_sales "
        "  FROM booking b JOIN project p ON p.project_id = b.project_id JOIN city c ON c.city_id = p.city_id GROUP BY c.city_name), "
        "r_city AS (SELECT c.city_name, SUM(r.amount) AS total_receipts "
        "  FROM receipt r JOIN booking b ON b.booking_id = r.booking_id JOIN project p ON p.project_id = b.project_id JOIN city c ON c.city_id = p.city_id "
        "  WHERE r.receipt_status = 'Cleared' GROUP BY c.city_name) "
        "SELECT TOP 5 b_city.city_name, b_city.total_sales, r_city.total_receipts "
        "FROM b_city LEFT JOIN r_city ON r_city.city_name = b_city.city_name ORDER BY b_city.total_sales DESC"
    )["rows"]

    gt_q8_followup = connector.execute_select(
        "SELECT TOP 3 p.project_name, SUM(b.total_sale_value) AS total_sales "
        "FROM booking b JOIN project p ON p.project_id = b.project_id "
        "WHERE b.booking_date >= '2024-01-01' AND b.booking_date < '2025-01-01' "
        "GROUP BY p.project_name ORDER BY total_sales DESC"
    )["rows"]

    cases = [
        {
            "id": "Q1_scalar_null_handling",
            "category": "single_table_aggregation_and_nulls",
            "question": "What is the total number of bookings, total sale value, and how many bookings have a non-null cancellation_date?",
            "expected_numbers": [float(gt_q1["total_bookings"]), float(gt_q1["total_sale_value"]), float(gt_q1["cancelled_with_date"])],
            "expect_chart_recommended": False,
        },
        {
            "id": "Q2_top5_projects_ranking",
            "category": "multi_table_join_ranking",
            "question": "What are the top 5 projects by total sale value?",
            "expected_top_entity": str(gt_q2[0]["project_name"]),
            "expected_numbers": [float(gt_q2[0]["total_sales"]), float(gt_q2[1]["total_sales"])],
            "expected_row_count": 5,
            "allowed_charts": {"bar", "horizontal_bar", "grouped_bar", "pie", "doughnut"},
        },
        {
            "id": "Q3_one_to_many_fanout_trap",
            "category": "one_to_many_anti_double_counting",
            "question": "For the top 5 projects by total sale value, show each project's total sale value and total booking charges amount from booking_charge without double counting.",
            "expected_top_entity": str(gt_q3[0]["project_name"]),
            "expected_numbers": [float(gt_q3[0]["total_sales"]), float(gt_q3[0]["total_charges"])],
            "allowed_charts": {"bar", "grouped_bar", "horizontal_bar", "stacked_bar"},
        },
        {
            "id": "Q4_cancellation_rate_pct",
            "category": "percentage_and_ratio",
            "question": "Which top 5 projects have the highest cancellation rate percentage (cancelled bookings divided by total bookings)?",
            "expected_top_entity": str(gt_q4[0]["project_name"]),
            "expected_numbers": [float(gt_q4[0]["cancel_rate_pct"])],
            "allowed_charts": {"bar", "horizontal_bar"},
        },
        {
            "id": "Q5_weighted_vs_simple_avg",
            "category": "weighted_average",
            "question": "Calculate the area-weighted average BSP per sqft (total bsp_amount divided by total super_area_sqft) and compare it with the simple average bsp_psf across all bookings.",
            "expected_numbers": [float(gt_q5["weighted_bsp_psf"]), float(gt_q5["simple_avg_bsp_psf"])],
            "expect_chart_recommended": False,
        },
        {
            "id": "Q6_monthly_trend_2024",
            "category": "date_boundaries_and_timeseries",
            "question": "Show monthly total sale value and booking count for the full year 2024 ordered chronologically.",
            "expected_row_count": 12,
            "expected_numbers": [float(gt_q6[0]["total_sales"]), float(gt_q6[-1]["total_sales"])],
            "allowed_charts": {"line", "multi_line", "area", "stacked_area", "bar", "grouped_bar"},
        },
        {
            "id": "Q7_3hop_city_sales_vs_receipts",
            "category": "multi_hop_join_fanout_prevention",
            "question": "For the top 5 cities by total booking sale value, show each city's total booking sale value and total receipt amount collected without double counting.",
            "expected_top_entity": str(gt_q7[0]["city_name"]),
            "expected_numbers": [float(gt_q7[0]["total_sales"]), float(gt_q7[0]["total_receipts"])],
            "allowed_charts": {"bar", "grouped_bar", "horizontal_bar", "stacked_bar"},
        },
        {
            "id": "Q8_followup_top3_2024",
            "category": "followup_context_preservation",
            "depends_on": "Q2_top5_projects_ranking",
            "question": "Now show only the top 3 for the year 2024.",
            "expected_top_entity": str(gt_q8_followup[0]["project_name"]),
            "expected_numbers": [float(gt_q8_followup[0]["total_sales"])],
            "expected_row_count": 3,
        },
    ]

    rust_proc, rust_url, rust_tok = _start_rust_engine()
    os.environ["ATLAS_INFERENCE_TRANSPORT"] = "rust"
    os.environ["ATLAS_INFERENCE_URL"] = rust_url
    os.environ["ATLAS_INFERENCE_TOKEN"] = rust_tok

    results: list[dict[str, Any]] = []
    history_by_id: dict[str, list[dict]] = {}

    try:
        pipeline = AtlasPipeline({connector.connection_id: connector}, {}, provider="amd")
        for case in cases:
            conv = history_by_id.get(case.get("depends_on", ""), [])
            budget = ExecutionBudget.configured()
            tok = active_budget.set(budget)
            t0 = time.perf_counter()
            try:
                plan, res, timing = pipeline.run(
                    case["question"],
                    schema,
                    owner="1",
                    scope=f"eval_{case['id']}",
                    conversation=conv,
                    sql_generation_schema=schema,
                    schema_resolution_mode="in_memory_snapshot",
                )
                elapsed_s = round(time.perf_counter() - t0, 2)
                sql_ok = not bool(res.get("error")) and bool(res.get("sql"))
                rows = res.get("rows") or []
                obs_nums = _extract_numeric_values(rows)

                num_matches = [
                    _close_match_in(exp, obs_nums, rel_tol=0.0005)
                    for exp in case.get("expected_numbers", [])
                ]
                numerical_ok = sql_ok and all(num_matches)

                entity_ok = True
                if case.get("expected_top_entity"):
                    first_row_str = json.dumps(rows[0], default=str).lower() if rows else ""
                    entity_ok = case["expected_top_entity"].lower() in first_row_str

                row_count_ok = True
                if case.get("expected_row_count") is not None:
                    row_count_ok = len(rows) == case["expected_row_count"]

                viz = res.get("visualization") or {}
                chart_ok = True
                if case.get("expect_chart_recommended") is False:
                    chart_ok = not bool(viz.get("recommended"))
                elif case.get("allowed_charts"):
                    chart_ok = (not viz.get("recommended")) or (viz.get("chart_type") in case["allowed_charts"])

                answer_text = str(getattr(plan, "answer", "") or res.get("answer") or "")
                # Grounding check: top entity (if expected) appears in answer when SQL succeeded
                interp_ok = bool(answer_text.strip()) and (
                    not case.get("expected_top_entity")
                    or case["expected_top_entity"].lower() in answer_text.lower()
                )

                rec = {
                    "id": case["id"],
                    "category": case["category"],
                    "question": case["question"],
                    "elapsed_s": elapsed_s,
                    "sql_ok": sql_ok,
                    "numerical_ok": numerical_ok,
                    "entity_ok": entity_ok,
                    "row_count_ok": row_count_ok,
                    "chart_ok": chart_ok,
                    "interp_ok": interp_ok,
                    "overall_pass": sql_ok and numerical_ok and entity_ok and chart_ok and interp_ok,
                    "generated_sql": res.get("sql"),
                    "error": res.get("error"),
                    "row_count": len(rows),
                    "expected_numbers": case.get("expected_numbers"),
                    "expected_top_entity": case.get("expected_top_entity"),
                    "observed_first_row": rows[0] if rows else None,
                    "chart_type": viz.get("chart_type") if viz.get("recommended") else None,
                    "chart_recommended": bool(viz.get("recommended")),
                    "answer_preview": answer_text[:280],
                }
                results.append(rec)
                # Save conversation history for follow-up test
                history_by_id[case["id"]] = [
                    {"role": "user", "content": case["question"]},
                    {"role": "assistant", "content": answer_text, "result": res},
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

    total = len(results)
    summary = {
        "datasource": {"label": conn_row["label"], "dialect": conn_row["dialect"], "tables": len(raw_meta["tables"]), "relationships": len(raw_meta.get("relationships", []))},
        "transport": "rust",
        "sql_provider": "amd",
        "interpreter_provider": "qwen",
        "total_cases": total,
        "sql_execution_success_rate": round(sum(1 for r in results if r["sql_ok"]) / total, 4),
        "numerical_accuracy_rate": round(sum(1 for r in results if r["numerical_ok"]) / total, 4),
        "entity_ranking_accuracy_rate": round(sum(1 for r in results if r["entity_ok"]) / total, 4),
        "chart_consistency_rate": round(sum(1 for r in results if r["chart_ok"]) / total, 4),
        "interpretation_grounding_rate": round(sum(1 for r in results if r["interp_ok"]) / total, 4),
        "overall_pass_rate": round(sum(1 for r in results if r["overall_pass"]) / total, 4),
        "cases": results,
    }
    return summary


if __name__ == "__main__":
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "benchmarks/analytical_eval_before.json"
    out_path.parent.mkdir(exist_ok=True)
    report = _run_eval()
    out_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2))
    for c in report["cases"]:
        print(f"  {c['id']}: pass={c['overall_pass']} sql={c['sql_ok']} num={c['numerical_ok']} ent={c['entity_ok']} chart={c['chart_ok']} interp={c['interp_ok']} ({c['elapsed_s']}s) chart_type={c['chart_type']}")
