"""Replay saved compact proposals without inference or production execution."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def replay(request_id, directory):
    from agent.reasoning.requirements import RequirementExtractor
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    requests, outputs = {}, []
    for path in (directory / "model_requests").glob("*.json"):
        value = json.loads(path.read_text(encoding="utf8"))
        if value.get("request_id") == request_id:
            requests[value["request_fingerprint"]] = value
    for path in (directory / "model_outputs").glob("*.json"):
        value = json.loads(path.read_text(encoding="utf8"))
        if value.get("request_id") == request_id and value.get("complete"):
            outputs.append(value)
    if not requests or not outputs:
        raise ValueError("No matching complete private request/response artifacts")
    result = []
    for value in outputs:
        request = requests[value["request_fingerprint"]]["request"]
        context = json.loads(next(m["content"] for m in request["messages"] if m["role"] == "user"))
        schema = deepcopy(context["schema"])
        for db in schema.get("sql", {}).get("databases", {}).values():
            for table in db.get("tables", {}).values():
                table["columns"] = {name: {"type": info if isinstance(info, str) else info["type"],
                    "nullable": name not in table.get("not_null", []), "primary_key": name in table.get("primary_key", [])}
                    for name, info in table.get("columns", {}).items()}
                table["unique_constraints"] = [{"column_names": key} for key in table.get("unique_keys", [])]
        class Provider:
            compact_planning = True
            def generate_analysis(self, *args): return value["content"]
        started = perf_counter()
        plan = RequirementExtractor(Provider()).propose(context["question"], schema)
        parsing = perf_counter() - started
        started = perf_counter()
        report, _ = verify_plan(plan, schema, context["question"])
        verification = perf_counter() - started
        repaired, _ = deterministic_repair(plan, report, schema, context["question"])
        if repaired:
            plan = repaired
            report, _ = verify_plan(plan, schema, context["question"])
        captured = {}
        class CaptureComplete(Exception): pass
        class CaptureProvider:
            compact_planning = True
            def generate_analysis(self, system, request, grammar):
                captured.update(json.loads(request))
                raise CaptureComplete()
        if not report.verified:
            try:
                RequirementExtractor(CaptureProvider()).propose(context["question"], schema, previous=plan, diagnostics=report.failures)
            except CaptureComplete:
                pass
        item = {"request_id": request_id, "request_fingerprint": value["request_fingerprint"],
            "question": context["question"], "live_model_calls": 0, "production_execution": False,
            "parsing_seconds": parsing, "verification_seconds": verification,
            "verified": report.verified, "plan": plan.model_dump(mode="json"),
            "failures": [d.model_dump(mode="json") for d in report.failures], "next_repair_context": captured}
        result.append(item)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-id", required=True)
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from config import DB_PATH
    result = replay(args.request_id, args.directory or Path(DB_PATH).parent)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, default=str), encoding="utf8")
    print(json.dumps([{"fingerprint": r["request_fingerprint"], "verified": r["verified"],
        "failures": len(r["failures"]), "repair_format": r["next_repair_context"].get("reply_format")} for r in result]))
