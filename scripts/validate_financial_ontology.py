"""Reproducible A–E rehearsals and read-only configured-service availability checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pandas as pd
import config
from agent.reasoning.analytical_ir import (AnalyticalPlan, Requirement, Node, SourceReference,
    NamedExpression, Expression, Order, OutputContract, OutputField, col)
from agent.reasoning.engine import ReasoningEngine
from agent.verification.question_constraints import metric_resolution_schema
from connectors.sqlalchemy_connector import SQLAlchemyConnector
from metadata.schema_inspector import inspect_dataframe

QUESTIONS = [
    "Which Restaurant_Location has the highest SUM(Order_Total) in Restaurant_Sales?",
    "Which restaurant generated the most revenue?",
    "Show average Order_Total by Restaurant_Location, sorted descending.",
    "Show all restaurants' profit.",
    "Which restaurant has the highest profit margin?",
]


class ReplayProvider:
    """An explicit IR fixture, never described as a real Qwen response."""
    def __init__(self, candidate):
        self.candidate = candidate

    def generate_analysis(self, system, raw, grammar):
        context = json.loads(raw)
        if "ontology" in context:
            return '{"proposals":[]}'
        value = self.candidate.model_dump(mode="json")
        value["version"] = "2.1"
        value["question_clauses"] = context["clauses"]
        value["requirements"][0]["source_clause_ids"] = [c["id"] for c in context["clauses"]]
        return json.dumps(value)


def candidate(source, case):
    label = "Revenue" if case == "B" else "Order_Total"
    aggregate = Expression(kind="aggregate", op="avg" if case == "C" else "sum", args=[col("s", "Order_Total")])
    return AnalyticalPlan(requirements=[Requirement(id="r", kind="output", text="analysis", evidence="analysis")],
        nodes=[Node(id="s", kind="source", source=source),
            Node(id="a", kind="aggregate", inputs=["s"], requirements=["r"], group_by=["Restaurant_Location"],
                 grain=["Restaurant_Location"], expressions=[
                     NamedExpression(name="Restaurant_Location", expression=col("s", "Restaurant_Location")),
                     NamedExpression(name=label, expression=aggregate)]),
            Node(id="o", kind="sort", inputs=["a"], requirements=["r"], limit=None if case == "C" else 1,
                 order_by=[Order(expression=col("a", label), descending=True), Order(expression=col("a", "Restaurant_Location"))])],
        output="o", contract=OutputContract(fields=[OutputField(name="Restaurant_Location", dtype="string", requirements=["r"]),
            OutputField(name=label, dtype="number", requirements=["r"])]))


def record(case, question, value, result, metrics, elapsed, phase):
    resolutions = metric_resolution_schema(question, value).get("metric_resolution_outcomes", [])
    return {"case": case, "phase": phase, "question": question,
        "resolved_concepts": [o["concept_id"] for o in resolutions if o.get("concept_id")],
        "semantic_outcomes": resolutions, "authorization_decision": [o["execution_authorized"] for o in resolutions],
        "verification_outcome": result.get("verification"), "execution_status": "executed" if result.get("verification", {}).get("status") == "VERIFIED" else "not_executed",
        "rows": result.get("rows", []), "model_calls": metrics["model_calls"], "wall_seconds": elapsed,
        "model_kind": "typed fixture replay, not live inference"}


def main():
    directory = ROOT / "artifacts" / "financial-ontology"
    directory.mkdir(exist_ok=True)
    os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(directory / "synthetic-query-audit.jsonl")
    os.environ["ATLAS_RESULT_DIRECTORY"] = str(directory / "synthetic-results")
    records = []
    frame = pd.DataFrame({"Restaurant_Location": ["A", "A", "B"], "Order_Total": [8., 12., 27.]})
    for backend in ("sqlite", "xlsx", "csv"):
        connector = None
        if backend == "sqlite":
            path = directory / "synthetic.db"
            with sqlite3.connect(path) as db:
                frame.to_sql("Restaurant_Sales", db, index=False, if_exists="replace")
            os.environ["ATLAS_LOCAL_DATABASE_ROOT"] = str(directory)
            connector = SQLAlchemyConnector("", 0, "", "", str(path), dialect="sqlite", connection_id="synthetic")
            value = {"sql": {"databases": {"synthetic": connector.get_schema_metadata()}}, "excel": {}}
            source = SourceReference(kind="sql", source_id="synthetic", table="Restaurant_Sales")
        else:
            path = directory / ("synthetic." + backend)
            if backend == "xlsx": frame.to_excel(path, index=False); frame = pd.read_excel(path)
            else: frame.to_csv(path, index=False); frame = pd.read_csv(path)
            value = {"sql": {"databases": {}}, "excel": {"Restaurant_Sales": inspect_dataframe(frame, "Restaurant_Sales")}}
            source = SourceReference(kind="excel", source_id="Restaurant_Sales", table="Restaurant_Sales")
        try:
            for case, question in zip("ABCDE", QUESTIONS):
                for phase in (["before", "proposed", "authorized"] if case == "B" else ["enabled"]):
                    config.ATLAS_FINANCIAL_ONTOLOGY_ENABLED = phase != "before"
                    current = dict(value)
                    if phase == "authorized":
                        current["authorized_inferred_metrics"] = [metric_resolution_schema(question, current)["metric_resolution_outcomes"][0]["candidate_id"]]
                    started = perf_counter()
                    _, result, metrics = ReasoningEngine(ReplayProvider(candidate(source, case))).run(question, current,
                        {"synthetic": connector} if connector else {}, {} if connector else {"Restaurant_Sales": frame})
                    entry = record(case, question, current, result, metrics, perf_counter() - started, phase)
                    entry["backend"] = backend
                    records.append(entry)
                    expected = case in "AC" or phase == "authorized"
                    assert (entry["execution_status"] == "executed") == expected, entry
                    if expected:
                        assert entry["rows"][0]["Restaurant_Location"] == "B", entry
                    if phase == "authorized":
                        assert result["metric_resolution"]["state"] == "INFERRED", entry
        finally:
            if connector: connector.close()
    services = {}
    from ollama import Client
    from agent.ollama_transport import client_options
    try:
        models = Client(host=config.OLLAMA_HOST, timeout=5, **client_options(config.OLLAMA_HOST)).list()
        services["qwen"] = {"available": config.OLLAMA_SCHEMA_MODEL in [m.model for m in models.models]}
    except Exception as exc:
        services["qwen"] = {"available": False, "error_type": type(exc).__name__}
    from connectors.database_store import DatabaseStore
    with sqlite3.connect(config.DB_PATH) as db:
        saved = db.execute("SELECT user_id,id FROM database_connections").fetchall()
    live = []
    for user, key in saved:
        connector = None
        try:
            connector = DatabaseStore().build_connector(user, key)
            inspected = connector.get_schema_metadata()
            services["sql"] = {"available": True, "table_count": len(inspected["tables"])}
        except Exception as exc:
            services["sql"] = {"available": False, "error_type": type(exc).__name__}
        finally:
            if connector: connector.close()
        for case, question in zip("ABCDE", QUESTIONS):
            live.append({"case": case, "question": question, "resolved_concept": None,
                "candidate_formula": None, "physical_operands": [], "evidence_status": "unavailable",
                "authorization_decision": "not_requested", "verification_outcome": "not_run",
                "execution_status": "not_run", "reason": "Configured-service acceptance requires reachable SQL Server and Qwen; see services."})
    output = {"synthetic_matrix": records, "services": services, "live_A_E": live,
        "permanent_environment_acceptance": False, "note": "Fixture replays prove integration contracts, not live Qwen behavior or business formula approval."}
    (directory / "validation.json").write_text(json.dumps(output, indent=2, default=str), encoding="utf8")
    print(json.dumps({"synthetic_checks": len(records), "services": services, "report": str(directory / "validation.json")}))


if __name__ == "__main__":
    main()
