"""Fresh configured-model tests on disposable, discovered SQLite metadata.

No saved source, security setting, or model setting is changed. Expected results
are computed in Python independently of generated plans/SQL. --prepare-only
checks fixture/oracles without claiming model or end-to-end success.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
from math import isclose
import os
from pathlib import Path
import random
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def fixture(path, reference, seed):
    from agent.reasoning.quantitative_semantics import shift_months
    rng = random.Random(seed)
    names = {name: name + "_" + str(rng.randrange(100000, 999999)) for name in
        ("events", "entities", "groups", "event_id", "entity_id", "group_id", "amount", "baseline", "rating", "recorded")}
    n = names
    rows = []
    for i in range(1, 37):
        entity = (i - 1) % 6 + 1
        rows.append({n["event_id"]: i, n["entity_id"]: entity, n["amount"]: float(11 * entity + i % 5),
            n["baseline"]: float(9 * entity + i % 3), n["rating"]: float((i + entity) % 9 + 1),
            n["recorded"]: shift_months(reference.replace(tzinfo=None), -(i % 18)).isoformat(sep=" ")})
    with closing(sqlite3.connect(path)) as db:
        db.execute(f'CREATE TABLE "{n["groups"]}" ("{n["group_id"]}" INTEGER PRIMARY KEY)')
        db.execute(f'CREATE TABLE "{n["entities"]}" ("{n["entity_id"]}" INTEGER PRIMARY KEY, "{n["group_id"]}" INTEGER NOT NULL REFERENCES "{n["groups"]}"("{n["group_id"]}"))')
        db.execute(f'CREATE TABLE "{n["events"]}" ("{n["event_id"]}" INTEGER PRIMARY KEY, "{n["entity_id"]}" INTEGER NOT NULL REFERENCES "{n["entities"]}"("{n["entity_id"]}"), "{n["amount"]}" REAL NOT NULL, "{n["baseline"]}" REAL NOT NULL, "{n["rating"]}" REAL NOT NULL, "{n["recorded"]}" DATETIME NOT NULL)')
        db.executemany(f'INSERT INTO "{n["groups"]}" VALUES (?)', [(1,), (2,)])
        db.executemany(f'INSERT INTO "{n["entities"]}" VALUES (?,?)', [(i, (i - 1) // 3 + 1) for i in range(1, 7)])
        db.executemany(f'INSERT INTO "{n["events"]}" VALUES (?,?,?,?,?,?)', [tuple(row.values()) for row in rows])
        db.commit()
    return n, rows


def cases(names, rows, reference):
    from agent.reasoning.quantitative_semantics import shift_months
    n = names
    def ids(predicate): return [{n["event_id"]: r[n["event_id"]]} for r in rows if predicate(r)]
    def date_of(row): return datetime.fromisoformat(row[n["recorded"]]).date()
    def aggregate(selected, field=n["entity_id"]):
        return [{field: key, "total": sum(r[n["amount"]] for r in selected if r[field] == key)} for key in sorted({r[field] for r in selected})]
    threshold, count, months, growth = 37, 3, 7, 17
    year = reference.year - 1
    start, end = shift_months(reference, -10).date(), shift_months(reference, -4).date()
    window = shift_months(reference, -months)
    scoped = [r for r in rows if window.replace(tzinfo=None) <= datetime.fromisoformat(r[n["recorded"]]) < reference.replace(tzinfo=None)]
    totals = aggregate(rows)
    ratings = {i: sum(r[n["rating"]] for r in rows if r[n["entity_id"]] == i) / sum(r[n["entity_id"]] == i for r in rows) for i in range(1, 7)}
    total_by_id = {r[n["entity_id"]]: r["total"] for r in totals}
    comparison, reference_comparison = [], []
    for i in range(1, 7):
        group = [j for j in range(1, 7) if (j - 1) // 3 == (i - 1) // 3]
        if ratings[i] > sum(ratings[j] for j in group) / len(group):
            reference_comparison.append({n["entity_id"]: i})
        if ratings[i] > sum(ratings[j] for j in group) / len(group) and total_by_id[i] < sum(total_by_id[j] for j in group) / len(group):
            comparison.append({n["entity_id"]: i})
    def item(category, question, expected):
        return {"category": category, "question": question, "expected_rows": expected, "ordered": category in {"ranking", "mixed_numeric_temporal", "followup"}, "expected_columns": list(expected[0]) if expected else [n["entity_id"] if category in {"comparative_aggregation", "reference_group"} else n["event_id"]]}
    entries = [
        item("simple_aggregation", f'Compute the overall total of {n["amount"]} in {n["events"]}. Return one field named total.', [{"total": sum(r[n["amount"]] for r in rows)}]),
        item("threshold", f'Show {n["event_id"]} from {n["events"]} where {n["amount"]} is more than {threshold}. Return only {n["event_id"]}.', ids(lambda r: r[n["amount"]] > threshold)),
        item("specific_year", f'Show {n["event_id"]} from {n["events"]} in {year} using {n["recorded"]}. Return only {n["event_id"]}.', ids(lambda r: date_of(r).year == year)),
        item("rolling_months", f'Show {n["event_id"]} from {n["events"]} during the last {months} months using {n["recorded"]}. Return only {n["event_id"]}.', ids(lambda r: r in scoped)),
        item("date_range", f'Show {n["event_id"]} from {n["events"]} between {start} and {end} using {n["recorded"]}. Include both calendar dates. Return only {n["event_id"]}.', ids(lambda r: start <= date_of(r) <= end)),
        item("percentage_growth", f'Show {n["event_id"]} from {n["events"]} where relative growth ({n["amount"]} - {n["baseline"]}) / {n["baseline"]} is above {growth}%. Return only {n["event_id"]}.', ids(lambda r: (r[n["amount"]] - r[n["baseline"]]) / r[n["baseline"]] > growth / 100)),
        item("ranking", f'Find the top {count} {n["entity_id"]} by total {n["amount"]} in {n["events"]}. Return {n["entity_id"]} and total, ordered by total descending.', sorted(totals, key=lambda r: -r["total"])[:count]),
        item("grouped_aggregation", f'Sum {n["amount"]} per {n["entity_id"]} in {n["events"]}. Return {n["entity_id"]} and total.', totals),
        item("reference_group", f'Find {n["entity_id"]} whose average {n["rating"]} is above their {n["group_id"]}\'s average. Use the unweighted mean of per-entity averages as the reference. Use {n["events"]} and its verified relationship through {n["entities"]}. Return only {n["entity_id"]}.', reference_comparison),
        item("comparative_aggregation", f'Find {n["entity_id"]} whose average {n["rating"]} is above the mean of entity averages in its {n["group_id"]}, and whose total {n["amount"]} is below the mean of entity totals in that group. Use {n["events"]} and the entity-to-group relationship in {n["entities"]}. Return only {n["entity_id"]}.', comparison),
        item("mixed_numeric_temporal", f'Find the top {count} {n["entity_id"]} by total {n["amount"]} during the last {months} months using {n["recorded"]} in {n["events"]}. Return {n["entity_id"]} and total, ordered by total descending.', sorted(aggregate(scoped), key=lambda r: -r["total"])[:count]),
        item("multi_table", f'Sum {n["amount"]} from {n["events"]} by {n["group_id"]} using its verified relationship through {n["entities"]}. Return {n["group_id"]} and total.', [{n["group_id"]: g, "total": sum(r[n["amount"]] for r in rows if (r[n["entity_id"]] - 1) // 3 + 1 == g)} for g in (1, 2)]),
    ]
    followup = item("followup", "Now show only the top 2 of those entities by total, preserving the time period and descending order.",
        sorted(aggregate(scoped), key=lambda row: -row["total"])[:2])
    followup["history"] = [{"role": "user", "content": next(case["question"] for case in entries if case["category"] == "mixed_numeric_temporal")}]
    entries.append(followup)
    return entries


def correct(actual, expected, columns, *, ordered=False):
    if len(actual) != len(expected) or any(set(row) != set(columns) for row in actual): return False
    key = lambda row: tuple(row[c] for c in columns)
    for left, right in zip(actual if ordered else sorted(actual, key=key), expected if ordered else sorted(expected, key=key)):
        for column in columns:
            a, b = left[column], right[column]
            if isinstance(b, (int, float)):
                if not isinstance(a, (int, float)) or not isclose(a, b, rel_tol=1e-9, abs_tol=1e-9): return False
            elif a != b: return False
    return True


def run(output, *, seed=211, prepare_only=False, categories=None):
    from agent.reasoning.engine import ReasoningEngine
    from agent.reasoning.quantitative_semantics import quantitative_context
    from agent.llm_provider import LLMProvider
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    from agent.reasoning.analytical_ir import AnalyticalPlan
    from connectors.sqlalchemy_connector import SQLAlchemyConnector
    reference = datetime.now(timezone.utc).replace(microsecond=0)
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    os.environ["ATLAS_DEBUG_ERRORS"] = "1"
    os.environ["ATLAS_QUERY_HISTORY_FILE"] = str(output.with_suffix(".audit.jsonl"))
    os.environ["ATLAS_RESULT_DIRECTORY"] = str(output.parent / (output.stem + "-results"))
    report = {"reference_timestamp": reference.isoformat(), "seed": seed, "source": "disposable_synthetic_database", "cases": []}
    def checkpoint(): output.write_text(json.dumps(report, indent=2, default=str), encoding="utf8")
    with TemporaryDirectory(prefix="quantitative-", dir=output.parent) as temp:
        path = Path(temp) / "fixture.db"
        names, rows = fixture(path, reference, seed)
        previous_root = os.environ.get("ATLAS_LOCAL_DATABASE_ROOT")
        os.environ["ATLAS_LOCAL_DATABASE_ROOT"] = str(Path(temp).resolve())
        connector = SQLAlchemyConnector("", 0, "", "", str(path.resolve()), dialect="sqlite", connection_id="validation_fixture")
        provider = None
        try:
            schema = {"sql": {"databases": {"validation_fixture": connector.get_schema_metadata()}}, "excel": {}}
            report["schema"] = schema
            report["cases"] = cases(names, rows, reference)
            if categories:
                unknown = set(categories) - {case["category"] for case in report["cases"]}
                if unknown: raise ValueError("Unknown validation categories: " + ", ".join(sorted(unknown)))
                report["cases"] = [case for case in report["cases"] if case["category"] in categories]
            for case in report["cases"]:
                case["normalized_evidence"] = quantitative_context(case["question"], schema, reference=reference)
                case["outcome"] = "NOT_ATTEMPTED" if prepare_only else "PENDING"
                assert correct(case["expected_rows"], case["expected_rows"], case["expected_columns"])
            checkpoint()
            if prepare_only: return report
            provider = LLMProvider()
            try:
                provider.client.list()
            except (ConnectionError, OSError) as exc:
                report["preflight"] = {"passed": False, "error_type": type(exc).__name__}
                for case in report["cases"]:
                    case.update(outcome="BLOCKED_MODEL_CONNECTION", model_calls=0, semantic_correctness=None)
                checkpoint()
                return report
            import config
            report["preflight"] = {"passed": True, "ollama_host": config.OLLAMA_HOST,
                "reasoning_model": config.OLLAMA_SCHEMA_MODEL, "sql_model": config.OLLAMA_SQL_MODEL}
            engine = ReasoningEngine(provider)
            from agent.orchestrator import DataAgent
            agent = DataAgent(sql_connectors={"validation_fixture": connector})
            agent.planner.llm = provider
            agent.reasoning_engine = engine
            for case in report["cases"]:
                budget = ExecutionBudget.configured()
                budget.reference_timestamp = reference
                token = active_budget.set(budget)
                start = perf_counter()
                try:
                    plan, result, metrics = agent.ask(case["question"], history=case.get("history"),
                        analysis_scope="validation", authorization="validation")
                    case.update(result=result, performance=metrics, total_seconds=perf_counter() - start,
                        semantic_correctness=correct(result.get("rows", []), case["expected_rows"], case["expected_columns"], ordered=case["ordered"]) if metrics["workflow_state"] == "COMPLETED" else False)
                    candidate = result.get("analysis_audit", {}).get("last_plan", {})
                    if isinstance(plan, AnalyticalPlan):
                        candidate = case["verified_plan"] = plan.model_dump(mode="json")
                    case["extracted_requirements"] = candidate.get("requirements", [])
                    case["selected_sources"] = [node["source"] for node in candidate.get("nodes", []) if node.get("source")]
                    audit_path = output.with_suffix(".audit.jsonl")
                    case["sql_audit"] = [item for line in audit_path.read_text(encoding="utf8").splitlines()
                        if (item := json.loads(line)).get("question") == case["question"]] if audit_path.exists() else []
                    case["outcome"] = "PASS" if case["semantic_correctness"] else "FAIL"
                except Exception as exc:
                    case.update(outcome="ERROR", semantic_correctness=False,
                        error={"type": type(exc).__name__, "message": str(exc)}, total_seconds=perf_counter() - start)
                finally:
                    active_budget.reset(token)
                    checkpoint()
                    print(json.dumps({"category": case["category"], "outcome": case["outcome"],
                        "seconds": case.get("total_seconds"), "model_calls": case.get("performance", {}).get("model_calls")}), flush=True)
        finally:
            connector.close()
            if provider: provider.client._client.close()
            if previous_root is None: os.environ.pop("ATLAS_LOCAL_DATABASE_ROOT", None)
            else: os.environ["ATLAS_LOCAL_DATABASE_ROOT"] = previous_root
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=211)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--categories", nargs="+")
    args = parser.parse_args()
    report = run(args.output, seed=args.seed, prepare_only=args.prepare_only, categories=args.categories)
    print(json.dumps({"outcomes": {case["category"]: case["outcome"] for case in report["cases"]}}))
