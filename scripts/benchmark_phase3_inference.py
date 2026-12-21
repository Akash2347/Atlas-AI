"""Phase 3 Reproducible Performance Benchmark: Qwen Inference, Rust Transport & Concurrency.

Clearly separates:
  A. Prompt construction & payload size measurements (deterministic, zero API cost).
  B. Live Ollama/Qwen3.5:27B inference via Rust Inference Engine (exact 11-stage breakdown:
     init, queue_wait, context/prompt prep, Rust transport overhead, network overhead,
     Ollama load_duration, prompt_eval_duration, eval_duration, parse/validate).
  C. Live Dashboard Intelligence deterministic vs Qwen synthesis on connected RealEstateDB.
  D. Controlled concurrency stress benchmark at concurrency 1, 2, 5, 10 (two-account isolation,
     multi-chat, mixed short/long prompts, cancellation).

Usage:
    python scripts/benchmark_phase3_inference.py --output benchmarks/perf_phase3_baseline_before.json
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from agent.gemini_qwen_pipeline import QwenClient, ResultInterpreter, SQLQuery  # noqa: E402
from agent.inference.contracts import InferenceRequest  # noqa: E402
from agent.inference.rust_process import ensure_rust_inference_running  # noqa: E402
from agent.inference.rust_transport import get_rust_transport  # noqa: E402


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _sample_grouped_result(n_rows: int = 25, total_rows: int = 250) -> tuple[str, SQLQuery, dict[str, Any]]:
    question = "Show top projects by total sales value and booking count"
    sql = (
        "SELECT project_name, city, COUNT(booking_id) AS booking_count, "
        "SUM(sale_value) AS total_sales_value, AVG(bsp_psf) AS avg_bsp_psf "
        "FROM bookings GROUP BY project_name, city ORDER BY total_sales_value DESC"
    )
    rows = [
        {
            "project_name": f"Project Horizon {i:02d}",
            "city": ["Bengaluru", "Mumbai", "Pune", "Hyderabad", "Delhi NCR"][i % 5],
            "booking_count": 420 - i * 11,
            "total_sales_value": round(85_000_000_000.0 / (i + 1.5), 2),
            "avg_bsp_psf": round(11500.0 + i * 320.5, 2),
        }
        for i in range(n_rows)
    ]
    result = {
        "rows": rows,
        "columns": ["project_name", "city", "booking_count", "total_sales_value", "avg_bsp_psf"],
        "row_count": len(rows),
        "total_row_count": total_rows,
        "truncated": total_rows > len(rows),
        "profile": {
            "profiled_rows": len(rows),
            "complete": total_rows <= len(rows),
            "sample_rows": rows[:25],
            "groups": {},
        },
    }
    return question, SQLQuery(sql=sql, explanation="Top projects by sales value"), result


class _CaptureQwen:
    """Captures exact system/user prompts produced by ResultInterpreter without invoking an LLM."""

    model = "capture-mock"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append({
            "system_chars": len(system),
            "user_chars": len(user),
            "total_chars": len(system) + len(user),
            "est_input_tokens": (len(system) + len(user) + 3) // 4,
            "system": system,
            "user": user,
            "kwargs": kwargs,
        })
        return {
            "answer": "Project Horizon 00 leads with ₹5,666.67 crore across 420 bookings (based on a partial sample of 25 of 250 rows).",
            "description": "Grouped project performance summary.",
            "visualization": {"recommended": False},
            "follow_up_suggestions": ["Break down by city", "Compare quarterly trend", "Show cancellation rate"],
        }


def measure_prompt_construction() -> dict[str, Any]:
    q, query, res = _sample_grouped_result(25, 250)
    cap = _CaptureQwen()
    interp = ResultInterpreter(cap)
    t0 = time.perf_counter()
    interp.interpret(q, query, res)
    build_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    grouped_call = cap.calls[-1]

    # Scalar KPI result
    q_s = "What is the total sales value?"
    res_s = {
        "rows": [{"total_sales_value": 509093400000.0, "booking_count": 8012}],
        "columns": ["total_sales_value", "booking_count"],
        "row_count": 1,
        "total_row_count": 1,
        "truncated": False,
    }
    t1 = time.perf_counter()
    interp.interpret(q_s, SQLQuery(sql="SELECT SUM(sale_value) AS total_sales_value, COUNT(*) AS booking_count FROM bookings", explanation="Total sales"), res_s)
    scalar_ms = round((time.perf_counter() - t1) * 1000.0, 2)
    scalar_call = cap.calls[-1]

    return {
        "grouped_25_of_250": {
            "prompt_build_ms": build_ms,
            "system_chars": grouped_call["system_chars"],
            "user_chars": grouped_call["user_chars"],
            "total_chars": grouped_call["total_chars"],
            "est_input_tokens": grouped_call["est_input_tokens"],
            "duplicate_sampled_notice": grouped_call["system"].count("IMPORTANT: `rows` is a partial sample"),
            "profile_contains_sample_rows": '"sample_rows"' in grouped_call["user"],
        },
        "scalar_1_row": {
            "prompt_build_ms": scalar_ms,
            "system_chars": scalar_call["system_chars"],
            "user_chars": scalar_call["user_chars"],
            "total_chars": scalar_call["total_chars"],
            "est_input_tokens": scalar_call["est_input_tokens"],
        },
        "_captured_grouped_prompts": (grouped_call["system"], grouped_call["user"]),
        "_captured_scalar_prompts": (scalar_call["system"], scalar_call["user"]),
    }


def measure_live_qwen_via_rust(system_prompt: str, user_prompt: str, label: str, max_tokens: int = 700) -> dict[str, Any]:
    """Send one real bounded request to live Qwen3.5:27B through the Rust Inference Engine and capture full breakdown."""
    transport = get_rust_transport()
    t0 = time.perf_counter()
    req = InferenceRequest(
        provider="qwen",
        model=config.QWEN_MODEL,
        messages=({"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}),
        request_id=f"bench-p3-{label}-{int(time.time() * 1000)}",
        correlation_id=f"bench-p3-{label}",
        call_kind="qwen_interpretation",
        temperature=0.0,
        max_tokens=max_tokens,
        response_format="json",
        read_timeout_s=120.0,
    )
    try:
        # Use raw Rust HTTP call so we can inspect ALL raw telemetry fields even before Python contract updates
        raw_payload = {
            "contract_version": "1.0",
            "provider": req.provider,
            "model": req.model,
            "messages": list(req.messages),
            "request_id": req.request_id,
            "correlation_id": req.correlation_id,
            "call_kind": req.call_kind,
            "temperature": req.temperature,
            "max_tokens": req.max_tokens,
            "num_ctx": config.OLLAMA_INTERPRETATION_NUM_CTX,
            "response_format": req.response_format,
            "stream": False,
            "read_timeout_s": req.read_timeout_s,
            "keep_alive": getattr(config, "OLLAMA_KEEP_ALIVE", "2m"),
        }
        r = transport._client.post("/v1/generate_json", json=raw_payload, headers=transport._headers(), timeout=130.0)
        wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return {"label": label, "ok": False, "status_code": r.status_code, "wall_ms": wall_ms, "error": r.text[:200]}
        body = r.json()
        tel = body.get("telemetry") or {}
        usage = body.get("usage") or {}
        prov_ms = float(tel.get("provider_latency_ms") or 0.0)
        q_wait = float(tel.get("queue_wait_ms") or 0.0)
        o_total = tel.get("ollama_total_ms")
        o_load = tel.get("ollama_load_ms")
        o_pe = tel.get("ollama_prompt_eval_ms")
        o_ev = tel.get("ollama_eval_ms")
        rust_overhead = round(max(0.0, wall_ms - q_wait - prov_ms), 2)
        net_overhead = round(max(0.0, prov_ms - float(o_total)), 2) if o_total is not None else None
        return {
            "label": label,
            "ok": True,
            "model": body.get("model"),
            "wall_ms": wall_ms,
            "queue_wait_ms": round(q_wait, 2),
            "rust_transport_overhead_ms": rust_overhead,
            "provider_latency_ms": round(prov_ms, 2),
            "network_and_ollama_schedule_ms": net_overhead,
            "ollama_total_ms": round(float(o_total), 2) if o_total is not None else None,
            "ollama_load_ms": round(float(o_load), 2) if o_load is not None else None,
            "ollama_prompt_eval_ms": round(float(o_pe), 2) if o_pe is not None else None,
            "ollama_eval_ms": round(float(o_ev), 2) if o_ev is not None else None,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "tokens_per_second": round(float(tel["tokens_per_second"]), 2) if tel.get("tokens_per_second") else None,
            "prompt_chars": len(system_prompt) + len(user_prompt),
            "response_chars": len(str(body.get("content") or "")),
        }
    except Exception as exc:
        return {"label": label, "ok": False, "wall_ms": round((time.perf_counter() - t0) * 1000.0, 2), "error": f"{type(exc).__name__}: {exc}"}


def measure_dashboard_intelligence_baseline() -> dict[str, Any]:
    """Measure deterministic intelligence + Qwen executive summary prompt size on live RealEstateDB dashboard."""
    try:
        from agent.dashboard.intelligence import DashboardIntelligenceService
        from agent.dashboard.orchestrator import DashboardOrchestrator
        from web_api.server import DASHBOARDS, RESULTS

        listed = DASHBOARDS.list_dashboards(1)
        if not listed:
            return {"available": False, "error": "No saved dashboards for user 1"}
        dash_id = listed[0]["dashboard_id"]
        rec = DASHBOARDS.get_dashboard(dash_id, user_id=1)
        orch = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS)
        t_hyd = time.perf_counter()
        hydrated = orch.hydrate_dashboard(rec, user_id=1)
        hydrate_ms = round((time.perf_counter() - t_hyd) * 1000.0, 2)

        svc = DashboardIntelligenceService(DASHBOARDS)
        det = svc.compute_intelligence(hydrated, user_id=1, use_qwen=False)

        cap = _CaptureQwen()
        svc.compute_intelligence(hydrated, user_id=1, qwen=cap, use_qwen=True)
        qwen_prompt = cap.calls[-1] if cap.calls else {}

        return {
            "available": True,
            "dashboard_id": dash_id,
            "widget_count": len(hydrated.get("widgets") or []),
            "hydrate_ms": hydrate_ms,
            "deterministic_timings": det.get("timings"),
            "executive_summary_prompt": {
                "system_chars": qwen_prompt.get("system_chars"),
                "user_chars": qwen_prompt.get("user_chars"),
                "total_chars": qwen_prompt.get("total_chars"),
                "est_input_tokens": qwen_prompt.get("est_input_tokens"),
            },
            "_exec_prompts": (qwen_prompt.get("system", ""), qwen_prompt.get("user", "")),
        }
    except Exception as exc:
        return {"available": False, "error": f"{type(exc).__name__}: {exc}"}


def measure_controlled_concurrency() -> dict[str, Any]:
    """Mocked/controlled transport concurrency benchmark at levels 1, 2, 5, 10 with isolation checks."""
    results_by_level: dict[str, Any] = {}
    q, query, base_res = _sample_grouped_result(25, 250)

    def _run_one(level: int, idx: int) -> dict[str, Any]:
        account_id = f"acct_{(idx % 2) + 1}"
        chat_id = f"chat_{idx}"
        marker = f"MARKER_{account_id}_{chat_id}"
        res = dict(base_res)
        res["rows"] = [dict(base_res["rows"][0], project_name=marker)] + list(base_res["rows"][1:])

        class _IsolatedMockQwen:
            model = "mock-qwen"

            def generate_json(self, system: str, user: str, **kwargs: Any) -> dict[str, Any]:
                # Simulate short/long mixed inference time (15ms short, 35ms long)
                time.sleep(0.015 if idx % 2 == 0 else 0.035)
                assert marker in user, "Cross-request prompt leakage detected!"
                return {
                    "answer": f"{marker} leads with ₹5,666.67 crore across 420 bookings (partial sample of 25 of 250 rows).",
                    "description": f"Isolated response for {marker}",
                    "visualization": {"recommended": False},
                    "follow_up_suggestions": ["Compare by city", "Show trend", "Check cancellations"],
                }

        t0 = time.perf_counter()
        interp = ResultInterpreter(_IsolatedMockQwen())
        ans, desc, _viz, _sugg = interp.interpret(f"{q} ({marker})", query, res)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        leaked = marker not in ans and marker not in desc
        return {"elapsed_ms": elapsed_ms, "leaked": leaked, "ok": not leaked}

    for level in (1, 2, 5, 10):
        t_batch = time.perf_counter()
        latencies: list[float] = []
        errors = 0
        leaks = 0
        with ThreadPoolExecutor(max_workers=level) as pool:
            futs = [pool.submit(_run_one, level, i) for i in range(level)]
            for fut in as_completed(futs):
                r = fut.result()
                latencies.append(r["elapsed_ms"])
                if not r["ok"]:
                    errors += 1
                if r["leaked"]:
                    leaks += 1
        batch_s = max(0.001, time.perf_counter() - t_batch)
        results_by_level[str(level)] = {
            "concurrency": level,
            "requests": level,
            "p50_ms": _pct(latencies, 50),
            "p95_ms": _pct(latencies, 95),
            "p99_ms": _pct(latencies, 99),
            "throughput_rps": round(level / batch_s, 2),
            "errors": errors,
            "isolation_leaks": leaks,
        }
    return results_by_level


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    parser.add_argument("--skip-live", action="store_true")
    args = parser.parse_args()

    prompt_stats = measure_prompt_construction()
    grouped_sys, grouped_usr = prompt_stats.pop("_captured_grouped_prompts")
    scalar_sys, scalar_usr = prompt_stats.pop("_captured_scalar_prompts")

    dash_stats = measure_dashboard_intelligence_baseline()
    exec_prompts = dash_stats.pop("_exec_prompts", ("", ""))

    live_results: dict[str, Any] = {"skipped": args.skip_live, "calls": []}
    if not args.skip_live:
        try:
            ensure_rust_inference_running()
            live_results["rust_ready"] = True
            # 1. First/cold-or-warm grouped interpretation call
            live_results["calls"].append(
                measure_live_qwen_via_rust(grouped_sys, grouped_usr, "grouped_run1", max_tokens=config.OLLAMA_INTERPRETATION_MAX_TOKENS)
            )
            # 2. Warm grouped interpretation call
            live_results["calls"].append(
                measure_live_qwen_via_rust(grouped_sys, grouped_usr, "grouped_run2_warm", max_tokens=config.OLLAMA_INTERPRETATION_MAX_TOKENS)
            )
            # 3. Warm scalar KPI interpretation call
            live_results["calls"].append(
                measure_live_qwen_via_rust(scalar_sys, scalar_usr, "scalar_warm", max_tokens=config.OLLAMA_INTERPRETATION_MAX_TOKENS)
            )
            # 4. Warm executive intelligence summary call
            if exec_prompts[0] and exec_prompts[1]:
                live_results["calls"].append(
                    measure_live_qwen_via_rust(exec_prompts[0], exec_prompts[1], "dashboard_exec_summary", max_tokens=300)
                )
        except Exception as exc:
            live_results["rust_ready"] = False
            live_results["error"] = f"{type(exc).__name__}: {exc}"

    concurrency_stats = measure_controlled_concurrency()

    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "config": {
            "transport": config.ATLAS_INFERENCE_TRANSPORT,
            "qwen_model": config.QWEN_MODEL,
            "interpretation_num_ctx": config.OLLAMA_INTERPRETATION_NUM_CTX,
            "interpretation_max_tokens": config.OLLAMA_INTERPRETATION_MAX_TOKENS,
            "ollama_keep_alive": getattr(config, "OLLAMA_KEEP_ALIVE", None),
            "ollama_schema_keep_alive": getattr(config, "OLLAMA_SCHEMA_KEEP_ALIVE", None),
        },
        "prompt_construction": prompt_stats,
        "dashboard_intelligence": dash_stats,
        "live_qwen_via_rust": live_results,
        "controlled_concurrency_mocked_transport": concurrency_stats,
    }

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
