"""Offline before/after routing and full-pipeline timings on disposable synthetic SQL.

Before-model latency is reported from diagnostics/artifacts, never simulated here.
This measures whether the prior grammar required a model and verifies actual new
results. No existing data source or user history is modified.
"""
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import sqlite3
import statistics
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from agent.orchestrator import DataAgent
    from agent.reasoning.requirements import _legacy_deterministic_plan
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    from metadata.schema_inspector import invalidate_cached_sql_schema
    artifacts = ROOT / "artifacts"
    artifacts.mkdir(exist_ok=True)
    output = {"scope": "Synthetic SQLite; elapsed seconds are not a live MySQL/SQL Server latency comparison", "cases": []}
    with ExitStack() as cleanup:
        temp = cleanup.enter_context(TemporaryDirectory(prefix="planning-fix-", dir=artifacts))
        path = Path(temp) / "synthetic.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE "RestaurantSales" ("row_key" INTEGER PRIMARY KEY, "reading" REAL)')
            db.executemany('INSERT INTO "RestaurantSales" VALUES (?,?)', [(n, n * 1.5) for n in range(1, 21)])
        os.environ["ATLAS_LOCAL_DATABASE_ROOTS"] = temp
        os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(Path(temp) / "query-audit.jsonl")
        connector = SQLAlchemyConnector("", 0, "", "", str(path), connection_id="synthetic", dialect="sqlite")
        cleanup.callback(connector.close)
        class NoModel:
            def generate_analysis(self, *args):
                raise AssertionError("These schema-grounded questions must not use a model")
        agent = DataAgent(sql_connectors={"synthetic": connector})
        agent.planner.llm = NoModel()
        schema = agent.build_schema_context(enrich=False)
        questions = ["Show me the first 10 records from the restaurant sales data.", "How many total records are in the database?"]
        for question in questions:
            samples, metrics, result = [], None, None
            for _ in range(10):
                _, result, metrics = agent.ask(question)
                samples.append(metrics["total_seconds"])
            expected = ([{"row_key": n, "reading": n * 1.5} for n in range(1, 11)] if question == questions[0] else [{"count": 20}])
            output["cases"].append({"question": question, "prior_grammar_has_plan": _legacy_deterministic_plan(question, schema) is not None,
                "new_model_calls": metrics["model_calls"], "median_seconds": statistics.median(samples), "cold_seconds": samples[0],
                "cache_hits": metrics["cache_hits"], "stages": metrics["stages"], "expected_match": result["rows"] == expected})
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE "AuxiliaryFacts" ("other_key" INTEGER PRIMARY KEY)')
        invalidate_cached_sql_schema(connector)
        agent = DataAgent(sql_connectors={"synthetic": connector}); agent.planner.llm = NoModel()
        _, result, metrics = agent.ask(questions[1])
        output["ambiguous_database_count"] = {"clarification": bool(result.get("clarification")), "model_calls": metrics["model_calls"], "rows": result["rows"]}
    destination = artifacts / "planning-fix-benchmark.json"
    destination.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
