"""Disposable local SQL Server fixture and real connector/compiler checks.

No existing database is modified. Test names and reference SQL below belong
only to this synthetic fixture, never to production analytical planning.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from agent.reasoning.requirements import deterministic_plan
from agent.verification.plan_verifier import verify_plan
from agent.compilation.sql_compiler import SQLCompiler
from agent.verification.compiled_query_verifier import verify_sql_artifact
from agent.verification.result_verifier import verify_result
from agent.reasoning.analytical_ir import AnalyticalPlan
from agent.reasoning.tot_controller import deterministic_repair
from execution.sql_executor import SQLExecutor
from agent.runtime.result_store import ResultStore, ResultUnavailable
from security.sql_validator import validate_select
from validate_live_restoration import DIRECTORY, prepare, DEFINITIONS, values, ranking_answer_matches


def prepare_generalization():
    from validate_live_generalization import relational_reference
    state = DIRECTORY / "mssql-generalization-fixture.json"
    host = r"lpc:.\SQLEXPRESS"
    if state.exists():
        return json.loads(state.read_text())
    database = "atlas_validation_" + uuid4().hex[:12]
    assert database.replace("_", "").isalnum() and database.startswith("atlas_validation_")
    master = SQLAlchemyConnector(host, 0, "", "", "master", dialect="mssql")
    try:
        with master.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f"CREATE DATABASE [{database}]"))
    finally:
        master.close()
    connector = SQLAlchemyConnector(host, 0, "", "", database, dialect="mssql")
    try:
        with connector.engine.begin() as connection:
            connection.execute(text("CREATE TABLE Segments (code NVARCHAR(32) NOT NULL PRIMARY KEY, label NVARCHAR(64))"))
            connection.execute(text("CREATE TABLE Measurements (unit NVARCHAR(32) NOT NULL REFERENCES Segments(code), tick INT NOT NULL, observed FLOAT, PRIMARY KEY(unit,tick))"))
            connection.execute(text("CREATE TABLE UnrelatedValues (entry INT PRIMARY KEY, amount FLOAT)"))
            with sqlite3.connect(relational_reference()) as source:
                for table in ("Segments", "Measurements", "UnrelatedValues"):
                    rows = source.execute(f'SELECT * FROM "{table}"').fetchall()
                    connection.exec_driver_sql(f"INSERT INTO [{table}] VALUES ({','.join('?' for _ in rows[0])})", rows)
        metadata = connector.get_schema_metadata()
        assert len(metadata["tables"]) == 3 and len(metadata["relationships"]) == 1
        key = {name for name, column in metadata["tables"]["Measurements"]["columns"].items() if column["primary_key"]}
        assert key == {"unit", "tick"}
        result = {"host": host, "port": 0, "database": database}
        state.write_text(json.dumps(result, indent=2))
        return result
    finally:
        connector.close()


def main():
    state = DIRECTORY / "mssql-fixture.json"
    host = r"lpc:.\SQLEXPRESS"
    if state.exists():
        database = json.loads(state.read_text())["database"]
    else:
        database = "atlas_validation_" + uuid4().hex[:12]
        assert database.startswith("atlas_validation_") and database.replace("_", "").isalnum()
        master = SQLAlchemyConnector(host, 0, "", "", "master", dialect="mssql")
        try:
            with master.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(text(f"CREATE DATABASE [{database}]"))
        finally:
            master.close()
        engine = create_engine(URL.create("mssql+pyodbc", host=host, database=database,
            query={"driver": "ODBC Driver 18 for SQL Server", "Trusted_Connection": "yes",
                   "Encrypt": "yes", "TrustServerCertificate": "yes"}))
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE Restaurants (restaurant_id INT PRIMARY KEY, restaurant_name NVARCHAR(64) NOT NULL, city NVARCHAR(64) NOT NULL, location NVARCHAR(64) NOT NULL UNIQUE)"))
                connection.execute(text("CREATE TABLE RestaurantSales (sale_id INT PRIMARY KEY, restaurant_id INT NOT NULL REFERENCES Restaurants(restaurant_id), sold_at DATE NOT NULL, net_amount FLOAT)"))
                connection.execute(text("CREATE TABLE CustomerReviews (review_id INT PRIMARY KEY, restaurant_id INT NOT NULL REFERENCES Restaurants(restaurant_id), recorded_at DATE NOT NULL, customer_score FLOAT)"))
                with sqlite3.connect(prepare()) as source:
                    for table in ("Restaurants", "RestaurantSales", "CustomerReviews"):
                        rows = source.execute(f'SELECT * FROM "{table}"').fetchall()
                        connection.exec_driver_sql(f"INSERT INTO [{table}] VALUES ({','.join('?' for _ in rows[0])})", rows)
        finally:
            engine.dispose()
        state.write_text(json.dumps({"host": host, "port": 0, "database": database}, indent=2))
    connector = SQLAlchemyConnector(host, 0, "", "", database, dialect="mssql", connection_id="mssql-fixture")
    try:
        metadata = connector.get_schema_metadata()
        assert len(metadata["tables"]) == 3 and len(metadata["relationships"]) == 2
        schema = {"sql": {"databases": {"mssql-fixture": {**metadata, "dialect": "mssql", "parameter_style": "named"}}}, "excel": {}}
        evidence = []
        for question, expected in [("How many records are in RestaurantSales?", 48),
                                   ("Calculate sum of net_amount from RestaurantSales", None)]:
            started = time.perf_counter()
            plan = deterministic_plan(question, schema)
            assert plan is not None and verify_plan(plan, schema, question)[0].verified
            artifact = SQLCompiler().compile(plan, schema)
            verify_sql_artifact(artifact, plan, schema)
            result = connector.execute_select(artifact.query.sql, artifact.query.parameters)
            value = next(iter(result["rows"][0].values()))
            if "sum" in question:
                with sqlite3.connect(prepare()) as source:
                    expected = source.execute("SELECT SUM(net_amount) FROM RestaurantSales").fetchone()[0]
            assert value == expected, (question, value, expected)
            evidence.append({"question": question, "correct": True, "sql": artifact.query.sql,
                             "actual": value, "expected": expected, "seconds": time.perf_counter() - started})
        saved = DIRECTORY / "live-sqlite-questions.json"
        if saved.exists():
            schema["verified_definitions"] = DEFINITIONS
            records = json.loads(saved.read_text())
            for number in (6, 12, 14, 15, 24, 27):
                record = next((r for r in records if r["case"] == number), None)
                if record is None:
                    continue
                started = time.perf_counter()
                captured = record["audit"]["plan"]
                if "nodes" not in captured:
                    captured = record["audit"]["private_result"]["analysis_audit"]["last_plan"]
                plan = AnalyticalPlan.model_validate(captured)
                for node in plan.nodes:
                    if node.source:
                        node.source.source_id = "mssql-fixture"
                question = record["question"]
                report, _ = verify_plan(plan, schema, question)
                repairs = 0
                if not report.verified:
                    repaired, affected = deterministic_repair(plan, report, schema, question)
                    assert repaired is not None and affected, report.model_dump()
                    plan, repairs = repaired, 1
                    report, _ = verify_plan(plan, schema, question)
                assert report.verified, report.model_dump()
                artifact = SQLCompiler().compile(plan, schema, question=question)
                verify_sql_artifact(artifact, plan, schema, question=question)
                result = verify_result(plan, SQLExecutor(connector).execute(artifact.query, schema=metadata))
                with sqlite3.connect(prepare()) as reference:
                    correct = ranking_answer_matches(number, result["rows"], reference)
                    if number == 15:
                        expected = dict(reference.execute("SELECT r.restaurant_id,SUM(s.net_amount) FROM Restaurants r LEFT JOIN RestaurantSales s USING(restaurant_id) GROUP BY r.restaurant_id"))
                        correct = {r["restaurant_id"]: r["total_sales"] for r in result["rows"]} == expected
                if correct is None:
                    correct = values(result["rows"]) == values(record["expected"])
                assert correct, (number, result["rows"], record["expected"])
                evidence.append({"case": number, "question": question, "correct": True,
                    "planning": "captured IR with full verification; no fresh model/API inference", "repairs": repairs,
                    "sql": artifact.query.sql, "rows": result["rows"], "seconds": time.perf_counter() - started})
        started = time.perf_counter()
        # Explicit test cardinality; this is not an application result cap.
        sql = "SELECT TOP (2505) ROW_NUMBER() OVER (ORDER BY a.sale_id,b.sale_id,c.sale_id) AS sequence FROM RestaurantSales a CROSS JOIN RestaurantSales b CROSS JOIN RestaurantSales c ORDER BY a.sale_id,b.sale_id,c.sale_id"
        validate_select(sql, allowed_tables=metadata["tables"], schema=metadata, dialect="mssql", parameter_style="named")
        store = ResultStore(DIRECTORY / "mssql-streaming-results")
        result = store.materialize(connector.iter_select(sql, batch_size=128), owner="mssql-validation", stable_order=True)
        last = store.page(result["result_id"], "mssql-validation", page=26, page_size=100)
        assert result["total_row_count"] == 2505 and len(result["rows"]) == 100
        assert [r["sequence"] for r in last["rows"]] == list(range(2501, 2506))
        exported = list(csv.reader(io.StringIO("".join(store.csv_chunks(result["result_id"], "mssql-validation")))))
        assert len(exported) == 2506 and exported[-1] == ["2505"]
        try:
            store.page(result["result_id"], "other-owner")
        except ResultUnavailable:
            pass
        else:
            raise AssertionError("A different owner could read the result")
        evidence.append({"check": "2505-row SQL Server streaming, pagination, full export and ownership",
                         "correct": True, "total_rows": 2505, "seconds": time.perf_counter() - started})
        (DIRECTORY / "mssql-connector-checks.json").write_text(json.dumps(evidence, indent=2))
        print(json.dumps({"tables": len(metadata["tables"]), "relationships": len(metadata["relationships"]), "checks": evidence}, indent=2))
    finally:
        connector.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare-generalization", action="store_true")
    if parser.parse_args().prepare_generalization:
        print(json.dumps(prepare_generalization()))
    else:
        main()
