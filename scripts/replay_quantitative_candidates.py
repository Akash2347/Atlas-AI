"""Replay complete saved proposals/patches with their captured source addresses."""
import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def replay(request_id, directory):
    from agent.reasoning.clause_coverage import decompose_question
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.planning_wire import VERSION, PATCH_VERSION
    from agent.verification.plan_verifier import verify_plan
    from agent.compilation.sql_compiler import SQLCompiler
    from agent.verification.compiled_query_verifier import verify_sql_artifact
    from agent.runtime.execution_budget import ExecutionBudget, active_budget
    outputs = {}
    for path in (directory / "model_outputs").glob("*.json"):
        item = json.loads(path.read_text(encoding="utf8"))
        if item.get("request_id") == request_id and item.get("complete"):
            outputs[item["request_fingerprint"]] = item["content"]
    proposals = []
    for path in (directory / "model_requests").glob("*.json"):
        item = json.loads(path.read_text(encoding="utf8"))
        if item.get("request_id") != request_id or item["request_fingerprint"] not in outputs: continue
        context = json.loads(next(m["content"] for m in item["request"]["messages"] if m["role"] == "user"))
        if context.get("reply_format") not in {VERSION, PATCH_VERSION}: continue
        proposals.append((context["time_context"], context, item["request_fingerprint"]))
    if not proposals: raise ValueError("No matching complete compact proposals")
    result, previous = [], None
    for _, context, signature in sorted(proposals):
        schema, sources = deepcopy(context["schema"]), {}
        for dbid, db in schema.get("sql", {}).get("databases", {}).items():
            for name, table in db.get("tables", {}).items():
                sources[table["ref"]] = {"kind": "sql", "source_id": dbid, "table": name}
                table["columns"] = {key: {**(info if isinstance(info, dict) else {"type": info}),
                    "nullable": key not in table.get("not_null", []), "primary_key": key in table.get("primary_key", [])}
                    for key, info in table["columns"].items()}
                table["unique_constraints"] = [{"column_names": keys} for keys in table.get("unique_keys", [])]
        for name, table in schema.get("excel", {}).items():
            sources[table["ref"]] = {"kind": "excel", "source_id": name, "table": name}
        budget = ExecutionBudget(reference_timestamp=datetime.fromisoformat(context["time_context"]))
        token = active_budget.set(budget)
        started = perf_counter()
        try:
            extractor = RequirementExtractor(object())
            plan = extractor._parse_proposal(outputs[signature], context["question"], schema, [],
                [c.model_dump() for c in decompose_question(context["question"])], "exploratory", sources=sources,
                previous=previous, repairable=set(context.get("repairable_nodes", [])))
            construction = perf_counter() - started
            started = perf_counter()
            report, _ = verify_plan(plan, schema, context["question"])
            item = {"request_id": request_id, "fingerprint": signature, "question": context["question"],
                "actual_model_calls": 0, "recorded_model_response": True, "live_execution": False,
                "verified": report.verified, "construction_seconds": construction, "verification_seconds": perf_counter() - started,
                "plan": plan.model_dump(mode="json"), "failures": [d.model_dump(mode="json") for d in report.failures]}
            if report.verified and schema.get("sql", {}).get("databases"):
                artifact = SQLCompiler().compile(plan, schema, question=context["question"])
                verify_sql_artifact(artifact, plan, schema, question=context["question"])
                item["sql"] = artifact.query.model_dump(mode="json")
                item["sql_artifact_verified"] = True
            result.append(item)
            previous = plan
        finally:
            active_budget.reset(token)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id", action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from config import DB_PATH
    values = [record for request_id in args.request_id for record in replay(request_id, Path(DB_PATH).parent)]
    args.output.write_text(json.dumps(values, indent=2, default=str), encoding="utf8")
    print(json.dumps([{"request_id": v["request_id"], "verified": v["verified"], "failures": len(v["failures"])} for v in values]))
