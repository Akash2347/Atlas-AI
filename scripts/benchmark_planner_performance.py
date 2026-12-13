"""Separate live planning benchmark over disposable, dynamically inspected data.

No production data or endpoints are changed. Baseline keeps the canonical wire;
optimized uses the compatible compact proposal codec. Real responses still pass
the complete engine and independent result oracle.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["baseline", "optimized"], required=True)
    parser.add_argument("--case", choices=["ranking", "comparison", "all"], default="comparison")
    parser.add_argument("--seconds", type=float, default=180)
    parser.add_argument("--output-tokens", type=int, default=8192)
    parser.add_argument("--production-budgets", action="store_true")
    parser.add_argument("--offline", action="store_true", help="Use scripted responses and report serialization footprints, not model speed")
    args = parser.parse_args()
    # Equal ceilings for the live A/B isolate representation savings. Production
    # compact planning uses its separate, smaller stage allowance.
    if not args.production_budgets:
        os.environ["ATLAS_PLANNING_MAX_TOKENS"] = str(args.output_tokens)
        os.environ["ATLAS_REASONING_MAX_TOKENS"] = str(args.output_tokens)
    directory = ROOT / "artifacts" / "planner-performance"
    directory.mkdir(parents=True, exist_ok=True)
    os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(directory / "query-audit.jsonl")
    os.environ["ATLAS_RESULT_DIRECTORY"] = str(directory / "results")
    os.environ["ATLAS_DEBUG_ERRORS"] = "1"
    from agent.llm_provider import LLMProvider
    from agent.reasoning.engine import ReasoningEngine
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    from test_general_analytical_execution import example_case
    from config import OLLAMA_HOST, OLLAMA_SCHEMA_MODEL, OLLAMA_SQL_MODEL, ATLAS_REASONING_NUM_CTX
    import httpx
    from agent.ollama_transport import client_options
    results = []
    with tempfile.TemporaryDirectory(prefix="planner-benchmark-", dir=directory) as temporary:
        os.environ["ATLAS_LOCAL_DATABASE_ROOT"] = temporary
        for comparison in ([False, True] if args.case == "all" else [args.case == "comparison"]):
            fixture, schema, question, connector, _, expected = example_case(Path(temporary) / str(comparison), comparison=comparison)
            budget = ExecutionBudget(max_reasoning_calls=1, max_sql_calls=1,
                model_operation_timeout_seconds=args.seconds)
            footprint = {}
            if args.offline:
                from test_planner_performance import fixture_wire
                from agent.compilation.sql_compiler import SQLCompiler
                class ScriptedProvider:
                    def generate_analysis(self, system, request, grammar):
                        context = json.loads(request)
                        if self.compact_planning:
                            value = fixture_wire(fixture, schema, context["clauses"])
                        else:
                            value = fixture.model_dump(mode="json", exclude_defaults=True)
                            value.pop("question_clauses", None)
                            value["version"] = "2.1"
                            for requirement in value["requirements"]:
                                requirement["source_clause_ids"] = [clause["id"] for clause in context["clauses"]]
                        result = json.dumps(value, separators=(",", ":"))
                        footprint.update(input_token_estimate=LLMProvider._estimated_tokens(system + request),
                            output_token_estimate=LLMProvider._estimated_tokens(result), generated_characters=len(result),
                            generated_operations=len(value["nodes"]))
                        return result
                    def generate_sql(self, *values, **options):
                        return SQLCompiler().compile(fixture, schema, question=question).query.model_dump_json()
                provider = ScriptedProvider()
            else:
                provider = LLMProvider()
            provider.compact_planning = args.variant == "optimized"
            if not args.production_budgets and not args.offline:
                original_chat = provider._chat
                def fixed_context(*values, **options):
                    if options.get("call_kind") == "reasoning": options["num_ctx"] = ATLAS_REASONING_NUM_CTX
                    return original_chat(*values, **options)
                provider._chat = fixed_context
            token = active_budget.set(budget)
            network = {}
            try:
                from time import perf_counter
                started = perf_counter()
                try:
                    if not args.offline:
                        response = httpx.get(OLLAMA_HOST.rstrip("/") + "/api/ps", timeout=5, **client_options(OLLAMA_HOST))
                        network = {"status": response.status_code, "round_trip_seconds": perf_counter() - started,
                            "models": [{k: model.get(k) for k in ("name", "size", "size_vram", "context_length")}
                                       for model in response.json().get("models", [])]}
                except (httpx.HTTPError, ValueError) as exc:
                    network = {"error_type": type(exc).__name__, "round_trip_seconds": perf_counter() - started}
                _, result, metrics = ReasoningEngine(provider).run(question, schema, {connector.connection_id: connector}, {})
                try:
                    if not args.offline:
                        loaded = httpx.get(OLLAMA_HOST.rstrip("/") + "/api/ps", timeout=5, **client_options(OLLAMA_HOST)).json()
                        network["after_models"] = [{k: model.get(k) for k in ("name", "size", "size_vram", "context_length")}
                                                   for model in loaded.get("models", [])]
                except (httpx.HTTPError, ValueError) as exc:
                    network["after_error_type"] = type(exc).__name__
                rows = result.get("rows", [])
                # Display aliases may differ from the fixture proposal; compare
                # independently computed labels and requested metric values.
                expected_labels = [row["label"] for row in expected]
                labels = [value for row in rows for name, value in row.items() if name == "label"]
                correct = result.get("verification", {}).get("status") == "VERIFIED" and labels == expected_labels
                if correct and not comparison:
                    correct = all(any(isinstance(value, (int, float)) and abs(value - oracle["revenue"]) < 1e-8
                                      for value in row.values()) for row, oracle in zip(rows, expected))
                item = {"variant": args.variant, "question": question, "schema_model": OLLAMA_SCHEMA_MODEL,
                    "sql_model": OLLAMA_SQL_MODEL, "operation_timeout_seconds": args.seconds,
                    "equal_output_ceiling": None if args.production_budgets else args.output_tokens,
                    "budget_mode": "production" if args.production_budgets else "equal_context_and_output",
                    "live_model": not args.offline, "serialization_footprint": footprint,
                    "endpoint_is_loopback": urlsplit(OLLAMA_HOST).hostname in {"localhost", "127.0.0.1", "::1"},
                    "endpoint_fingerprint": hashlib.sha256(OLLAMA_HOST.encode()).hexdigest(), "network": network,
                    "success": correct, "rows": rows, "expected_rows": expected,
                    "verification": result.get("verification"), "error": result.get("error"), "performance": metrics,
                    "context": result.get("analysis_audit", {}).get("planning_context", [])}
                results.append(item)
                filename = args.variant + ("-offline" if args.offline else "-production" if args.production_budgets else "") + ".json"
                (directory / filename).write_text(json.dumps(results, indent=2, default=str), encoding="utf8")
                print(json.dumps({"variant": args.variant, "success": correct, "seconds": metrics["engine_seconds"],
                    "model_calls": metrics["model_calls"], "error_code": (result.get("error") or {}).get("code")}), flush=True)
            finally:
                active_budget.reset(token)
                connector.close()


if __name__ == "__main__":
    main()
