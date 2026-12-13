"""Reproducible synthetic benchmark. --live uses the two configured local models.

Legacy SQL proposal latency is measured independently of Atlas 2.0 (no fabricated
baseline model timings). No existing user databases/files are opened or modified.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sqlite3
import statistics
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--only-new", action="store_true", help="Skip the legacy model after an already measured baseline")
    parser.add_argument("--reasoning-case", action="store_true", help="Exercise a question outside the complete deterministic grammar")
    parser.add_argument("--output", default="artifacts/atlas-benchmark.json")
    parser.add_argument("--iterations", type=int, default=10)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()
    from agent.planner import QueryPlanner
    from agent.reasoning.engine import ReasoningEngine
    from agent.llm_provider import LLMProvider
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from metadata.schema_inspector import inspect_sql_database, compact_schema
    from execution.sql_executor import SQLExecutor
    import config

    output = {"mode": "live-local-Ollama" if args.live else "deterministic-offline",
              "models": {"reasoning": config.OLLAMA_SCHEMA_MODEL, "sql": config.OLLAMA_SQL_MODEL},
              "baseline": "Existing QueryPlanner.generate_sql_plan + SQLExecutor, not historical full-service latency",
              "cases": [], "limitations": ["Synthetic SQLite data; no live MySQL or SQL Server comparison",
                                              "No broad natural-language accuracy claim from this small sample"]}
    with ExitStack() as cleanup:
        temp = cleanup.enter_context(TemporaryDirectory(prefix="atlas-benchmark-", dir=ROOT / "artifacts"))
        path = Path(temp) / "fixture.db"
        db = sqlite3.connect(path)
        db.execute('CREATE TABLE "Measurements" ("record_id" INTEGER PRIMARY KEY, "segment" TEXT, "reading" REAL)')
        db.executemany('INSERT INTO "Measurements" VALUES (?,?,?)', [(1, "a", 4), (2, "a", 6), (3, "b", 8)])
        db.commit(); db.close()
        os.environ["ATLAS_LOCAL_DATABASE_ROOT"] = temp
        os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(Path(temp) / "query_audit.jsonl")
        connector = SQLAlchemyConnector("", 0, "", "", str(path), connection_id="benchmark", dialect="sqlite")
        cleanup.callback(connector.close)
        schema = {"sql": {"databases": {"benchmark": compact_schema(inspect_sql_database(connector))}}, "excel": {}}
        class BenchmarkProvider(LLMProvider):
            def __init__(self):
                super().__init__()
                self.analysis_outputs = []
            def generate_analysis(self, *values):
                raw = super().generate_analysis(*values)
                self.analysis_outputs.append(raw)
                return raw
        provider = BenchmarkProvider() if args.live else object()
        engine = ReasoningEngine(provider)
        questions = [("count rows in Measurements", [{"count": 3}])]
        questions.append(("Calculate the sum of reading from Measurements grouped by segment.", None))
        if args.reasoning_case:
            questions = [("For each segment of Measurements, what is the sum of reading?", None)]
        for question, expected in questions:
            case = {"question": question, "expected": expected}
            if args.live and not args.only_new:
                budget = ExecutionBudget(max_reasoning_calls=3, max_sql_calls=3, timeout_seconds=args.timeout)
                context = active_budget.set(budget)
                started = time.perf_counter()
                try:
                    planner = QueryPlanner()
                    proposal = planner.generate_sql_plan(question, schema)
                    result = SQLExecutor(connector).execute(proposal, schema=schema["sql"]["databases"]["benchmark"])
                    case["legacy"] = {"seconds": time.perf_counter() - started, "rows": result["rows"],
                                      "sql_calls": budget.sql_calls, "reasoning_calls": budget.reasoning_calls,
                                      "prompt_tokens": budget.prompt_tokens, "completion_tokens": budget.completion_tokens}
                except Exception as exc:
                    case["legacy"] = {"seconds": time.perf_counter() - started, "error_type": type(exc).__name__,
                                      "sql_calls": budget.sql_calls, "reasoning_calls": budget.reasoning_calls}
                finally:
                    active_budget.reset(context)
            timings = []
            repeats = 1 if args.live else max(1, args.iterations)
            for i in range(repeats):
                plan, result, metrics = engine.run(question, schema, {"benchmark": connector}, {})
                timings.append(metrics["total_seconds"])
                if i == 0:
                    case["new_cold"] = {"metrics": metrics, "rows": result.get("rows"),
                                        "verification": result.get("verification")}
                case["new_last"] = {"metrics": metrics, "rows": result.get("rows")}
            case["new_median_seconds"] = statistics.median(timings)
            case["expected_match"] = result.get("rows") == expected if expected is not None else None
            if expected is None:
                rows = result.get("rows") or []
                # Independent expected grouping; aliases are model-generated.
                numeric = sorted([v for row in rows for v in row.values() if isinstance(v, (int, float))])
                categories = sorted([v for row in rows for v in row.values() if isinstance(v, str)])
                case["expected_match"] = numeric == [8, 10] and categories == ["a", "b"]
            output["cases"].append(case)
            print(json.dumps(case, default=str), flush=True)
        # Measured fixture corpus, separate from broad natural-language accuracy.
        from agent.reasoning.requirements import deterministic_plan
        from agent.reasoning.analytical_ir import Requirement
        from agent.verification.plan_verifier import verify_plan
        from agent.compilation.sql_compiler import SQLCompiler
        import copy
        valid_questions = ["count rows in Measurements", "sum reading from Measurements",
                           "average reading from Measurements", "min reading from Measurements",
                           "max reading from Measurements", "show records from Measurements",
                           "sum reading from Measurements by segment"]
        valid = [deterministic_plan(q, schema) for q in valid_questions]
        rejected_valid = sum(not verify_plan(p, schema)[0].verified for p in valid)
        compiled = sum(bool(SQLCompiler().compile(p, schema)) for p in valid)
        faults = []
        unknown_table = copy.deepcopy(valid[1]); unknown_table.nodes[0].source.table = "not_discovered"
        faults.append(unknown_table)
        unknown_column = copy.deepcopy(valid[1]); unknown_column.nodes[-1].expressions[0].expression.args[0].name = "not_discovered"
        faults.append(unknown_column)
        omitted_requirement = copy.deepcopy(valid[1]); omitted_requirement.requirements.append(Requirement(id="uncovered", kind="output", text="other", evidence="other"))
        faults.append(omitted_requirement)
        bad_grain = copy.deepcopy(valid[-1]); bad_grain.nodes[-1].grain = []
        faults.append(bad_grain)
        bad_type = copy.deepcopy(valid[1]); bad_type.contract.fields[0].dtype = "boolean"
        faults.append(bad_type)
        bad_output = copy.deepcopy(valid[1]); bad_output.contract.fields[0].name = "not_projected"
        faults.append(bad_output)
        rejected_faults = sum(not verify_plan(p, schema)[0].verified for p in faults)
        output["verification_fixture_corpus"] = {
            "valid_plans": len(valid), "false_rejections": rejected_valid,
            "false_rejection_rate": rejected_valid / len(valid),
            "invalid_plans": len(faults), "invalid_plan_rejections": rejected_faults,
            "invalid_plan_rejection_rate": rejected_faults / len(faults),
            "compiler_supported_valid_plans": compiled, "compiler_coverage": compiled / len(valid),
            "scope": "Small deterministic synthetic fixture corpus; not arbitrary business/NL accuracy"}
        connector.close()
        if args.live:
            # Synthetic proposals only, to diagnose measured model-format failures.
            output["synthetic_model_proposals"] = provider.analysis_outputs
    destination = ROOT / args.output
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(output, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
