"""Read-only live checks using saved Atlas sources, models and security settings.

Use --request-id to recover the exact question/source scope from private evidence.
No endpoint, credentials, database rows, TLS options or timeout settings change.
"""
import argparse
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main(request_id, output):
    import config
    import pyodbc
    from agent.llm_provider import LLMProvider
    from agent.ollama_transport import client_options
    from agent.reasoning.engine import ReasoningEngine
    from agent.reasoning.requirements import RequirementExtractor, deterministic_plan
    from agent.verification.plan_verifier import verify_plan
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.compilation.model_sql import generate_verified_sql
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    from connectors.database_store import DatabaseStore
    from connectors.connection_diagnostics import diagnose_connection_failure

    context = None
    for path in (Path(config.DB_PATH).parent / "model_requests").glob("*.json"):
        item = json.loads(path.read_text(encoding="utf8"))
        if item.get("request_id") == request_id:
            context = json.loads(next(m["content"] for m in item["request"]["messages"] if m["role"] == "user"))
            break
    if context is None:
        raise ValueError("No saved request evidence for that request ID")
    source_ids = list(context["schema"].get("sql", {}).get("databases", {}))
    if len(source_ids) != 1:
        raise ValueError("This validation requires one explicitly selected saved SQL source")
    key = source_ids[0]
    with sqlite3.connect(config.DB_PATH) as db:
        row = db.execute("SELECT user_id FROM database_connections WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError("The selected saved source no longer exists")
    output.parent.mkdir(parents=True, exist_ok=True)
    os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(output.with_suffix(".audit.jsonl"))
    os.environ["ATLAS_RESULT_DIRECTORY"] = str(output.parent / (output.stem + "-results"))
    records = {"request_id": request_id, "question": context["question"], "schema_origin": "recorded_request",
        "models": {"reasoning": config.OLLAMA_SCHEMA_MODEL, "sql": config.OLLAMA_SQL_MODEL},
        "ollama_header_names": sorted(client_options(config.OLLAMA_HOST).get("headers", {})), "odbc_drivers": pyodbc.drivers()}
    provider = LLMProvider()
    connector = DatabaseStore().build_connector(row[0], key)
    credentials = DatabaseStore().get_credentials(row[0], key)
    def failure(exc):
        chain, current, seen = [], exc, set()
        while current is not None and id(current) not in seen and len(chain) < 8:
            seen.add(id(current))
            chain.append({"type": type(current).__name__, "errno": getattr(current, "errno", None), "winerror": getattr(current, "winerror", None)})
            nested = current.args[0] if current.args and isinstance(current.args[0], BaseException) else None
            current = current.__cause__ or current.__context__ or nested
        return {"error_type": type(exc).__name__, "chain": chain}
    def checkpoint():
        output.write_text(json.dumps(records, indent=2, default=str), encoding="utf8")
    try:
        started = perf_counter()
        try:
            response = provider.client.list()
            records["discovery"] = {"passed": True, "models": [m.model for m in response.models]}
        except Exception as exc:
            records["discovery"] = {"passed": False, **failure(exc)}
        records["discovery"]["seconds"] = perf_counter() - started
        schema = context["schema"]
        try:
            with socket.create_connection((connector.host, connector.port), timeout=config.ATLAS_DB_CONNECT_TIMEOUT_SECONDS):
                records["sql_tcp"] = {"passed": True}
        except OSError as exc:
            records["sql_tcp"] = {"passed": False, **failure(exc)}
        dsn = connector.engine.dialect.create_connect_args(connector.engine.url)[0][0]
        if credentials["password"]:
            dsn = dsn.replace(credentials["password"], "<redacted>")
        records["sql_configuration"] = {"connection_id": key, "odbc_connect_string": re.sub(r"(?i)PWD=[^;]*", "PWD=<redacted>", dsn),
            "windows_authentication": not credentials["username"], "encryption_options": dict(connector.engine.url.query)}
        connected = False
        try:
            metadata = connector.get_schema_metadata()
            schema = {"sql": {"databases": {key: metadata}}, "excel": {}}
            records["sql_connection"] = {"passed": True, "table_count": len(metadata.get("tables", {}))}
            records["schema_origin"], connected = "live_discovery", True
        except Exception as exc:
            diagnostic = str(getattr(exc, "orig", exc))
            if credentials["password"]: diagnostic = diagnostic.replace(credentials["password"], "<redacted>")
            records["sql_connection"] = {"passed": False, **failure(exc), "full_odbc_diagnostic": diagnostic,
                "explanation": diagnose_connection_failure(exc)}
        checkpoint()
        if connected:
            _, result, metrics = ReasoningEngine(provider).run(context["question"], schema, {key: connector}, {})
            records["complete_analysis"] = {"passed": result.get("verification", {}).get("status") == "VERIFIED",
                "verification": result.get("verification"), "error": result.get("error"), "rows": result.get("rows"), "performance": metrics}
            checkpoint()
        else:
            records["complete_analysis"] = {"passed": False, "blocked": "SQL connection failed; no production query can execute"}
            budget = ExecutionBudget.configured()
            token = active_budget.set(budget)
            started = perf_counter()
            try:
                with budget.stage("structured_planning"):
                    plan = RequirementExtractor(provider).propose(context["question"], schema)
                report, _ = verify_plan(plan, schema, context["question"])
                records["qwen_planning"] = {"passed": report.verified, "schema_origin": records["schema_origin"],
                    "failures": [d.model_dump(mode="json") for d in report.failures]}
            except Exception as exc:
                records["qwen_planning"] = {"passed": False, **failure(exc)}
            finally:
                records["qwen_planning"].update(seconds=perf_counter() - started, model_calls=budget.reasoning_calls, model_metrics=budget.model_metrics)
                active_budget.reset(token)
                checkpoint()
        # A separately labelled SQL-model smoke check remains possible even when
        # inference did not produce a valid plan or the database cannot connect.
        if not connected or not records["complete_analysis"]["passed"]:
            tables = list(schema["sql"]["databases"][key].get("tables", {}))
            budget = ExecutionBudget.configured()
            token = active_budget.set(budget)
            started = perf_counter()
            try:
                if len(tables) != 1:
                    raise ValueError("SQL smoke check needs one unambiguous table")
                question = "Count rows in " + tables[0]
                plan = deterministic_plan(question, schema)
                assert plan is not None and verify_plan(plan, schema, question)[0].verified
                expected = SQLCompiler().compile(plan, schema, question=question)
                artifact, rejected = generate_verified_sql(provider, plan, schema, expected, budget)
                verify_sql_artifact(artifact, plan, schema, question=question)
                records["omnisql_smoke"] = {"passed": artifact.generation == "omnisql", "generation": artifact.generation,
                    "question": question, "executed": False, "rejections": rejected}
            except Exception as exc:
                records["omnisql_smoke"] = {"passed": False, **failure(exc)}
            finally:
                records["omnisql_smoke"].update(seconds=perf_counter() - started, model_calls=budget.sql_calls, model_metrics=budget.model_metrics)
                active_budget.reset(token)
                checkpoint()
    finally:
        connector.close()
        provider.client._client.close()
    print(json.dumps({k: {name: value for name, value in v.items() if name in {"passed", "blocked", "seconds", "model_calls"}}
                      for k, v in records.items() if isinstance(v, dict)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    main(args.request_id, args.output)
