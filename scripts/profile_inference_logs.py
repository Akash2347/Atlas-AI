"""Summarize existing local inference evidence without running a model."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
from statistics import mean, median

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"


def read_log(path):
    raw = path.read_bytes()
    return raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig", errors="replace")


def parse_calls(text, filename):
    pattern = re.compile(r"(?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})[^\n]*?ollama_call model=(?P<model>\S+)(?P<metrics>.*?)(?=\n\d{4}-\d{2}-\d{2} |\nINFO:|\Z)", re.S)
    for match in pattern.finditer(text):
        values = dict(re.findall(r"\b([a-z_]+)=([^\s]+)", match["metrics"]))
        row = {"timestamp": match["time"], "model": match["model"], "log": filename,
               "request_id": values.get("request_id")}
        for key in ("duration_s", "generated_tokens", "prompt_tokens", "load_ms", "prompt_eval_ms", "eval_ms"):
            try:
                row[key] = float(values[key])
            except (KeyError, ValueError):
                row[key] = None
        if row["duration_s"] is not None:
            yield row


def summarize(rows):
    valid = [r for r in rows if r["eval_ms"] is not None and r["generated_tokens"] is not None and r["eval_ms"] > 0]
    loading = [r["load_ms"] / 1000 for r in rows if r["load_ms"] is not None]
    inference = [(r["prompt_eval_ms"] + r["eval_ms"]) / 1000 for r in valid if r["prompt_eval_ms"] is not None]
    cold = [t for t in loading if t >= 1]
    return {"recorded_calls": len(rows), "token_timed_calls": len(valid),
        "mean_wall_seconds_all_attempts": mean(r["duration_s"] for r in rows) if rows else None,
        "mean_wall_seconds_timed_calls": mean(r["duration_s"] for r in valid) if valid else None,
        "median_wall_seconds": median(r["duration_s"] for r in rows) if rows else None,
        "mean_inference_seconds_excluding_load": mean(inference) if inference else None,
        "weighted_generated_tokens_per_second": sum(r["generated_tokens"] for r in valid) / (sum(r["eval_ms"] for r in valid) / 1000) if valid else None,
        "generated_tokens": sum(r["generated_tokens"] for r in valid),
        "total_wall_seconds": sum(r["duration_s"] for r in rows),
        "total_timed_inference_seconds": sum(inference), "total_loading_seconds": sum(loading),
        "mean_loading_seconds": mean(loading) if loading else None,
        "cold_load_calls_ge_1s": len(cold), "mean_cold_loading_seconds": mean(cold) if cold else None,
        "wall_seconds_without_token_timing": sum(r["duration_s"] for r in rows if r not in valid)}


def main():
    calls, seen = [], set()
    # Native inference processes also emit real timing records. Unit-test logs
    # can contain mocked SDK timings, so they are never inference evidence.
    paths = {path for pattern in ("*backend*.log", "*live-omni*.txt") for path in ARTIFACTS.glob(pattern)}
    for path in sorted(paths):
        for row in parse_calls(read_log(path), path.name):
            identity = row["timestamp"], row["model"], row["duration_s"]
            if identity not in seen:
                calls.append(row)
                seen.add(identity)
    grouped, latest = defaultdict(list), defaultdict(list)
    for row in calls:
        grouped[row["model"]].append(row)
        if row["log"] == "restore-backend-23.log":
            latest[row["model"]].append(row)
    questions = []
    directory = ARTIFACTS / "live-restoration"
    for filename in ("live-sqlite-questions.json", "live-mysql-questions.json", "live-mssql-questions.json", "live-generalization.json", "live-generalization-supported.json"):
        path = directory / filename
        if path.exists():
            for record in json.loads(path.read_text()):
                result = (record.get("terminal") or {}).get("result") or {}
                performance = result.get("performance") or {}
                if performance.get("model_calls") is not None:
                    questions.append({"case": record["case"], "source": record.get("backend", record.get("source")),
                        "correct": record.get("correct"), "clarification": bool(result.get("clarification")),
                        "model_calls": performance["model_calls"], "reasoning_calls": performance.get("reasoning_model_calls", 0),
                        "sql_calls": performance.get("sql_generation_calls", 0), "seconds": record["elapsed_seconds"],
                        "model_seconds": performance.get("model_seconds", 0), "stages": performance.get("stages", {})})
    def question_stats(rows):
        return {"requests": len(rows), "mean_model_calls": mean(r["model_calls"] for r in rows) if rows else None,
                "mean_qwen_calls": mean(r["reasoning_calls"] for r in rows) if rows else None,
                "mean_sql_calls": mean(r["sql_calls"] for r in rows) if rows else None,
                "zero_model_requests": sum(r["model_calls"] == 0 for r in rows),
                "minimum_calls": min((r["model_calls"] for r in rows), default=None),
                "maximum_calls": max((r["model_calls"] for r in rows), default=None),
                "total_http_seconds": sum(r["seconds"] for r in rows), "total_model_wall_seconds": sum(r["model_seconds"] for r in rows),
                "total_queue_seconds": sum(r["stages"].get("model_queue", 0) + r["stages"].get("workspace_queue", 0) for r in rows)}
    tests = []
    for path in sorted(ARTIFACTS.glob("restore*.txt")):
        summaries = re.findall(r"(\d+) passed[^\r\n]*? in ([\d.]+)s", read_log(path))
        if summaries:
            tests.append({"file": path.name, "passed": int(summaries[-1][0]), "seconds": float(summaries[-1][1])})
    report = {"generated_at": datetime.now().astimezone().isoformat(),
        "profile_scope": "Deduplicated backend/native inference logs; mocked unit-test output is excluded; uncaptured work is not inferred",
        "all_recorded_models": {k: summarize(v) for k, v in grouped.items()},
        "current_legacy_cycle": {k: summarize(v) for k, v in latest.items()},
        "latest_saved_questions": question_stats(questions),
        "correct_executed_questions": question_stats([r for r in questions if r["correct"] and not r["clarification"]]),
        "correct_clarifications": question_stats([r for r in questions if r["correct"] and r["clarification"]]),
        "failed_questions": question_stats([r for r in questions if not r["correct"]]),
        "first_call": min((r["timestamp"] for r in calls), default=None),
        "last_call": max((r["timestamp"] for r in calls), default=None),
        "recorded_pytest_runs": {"runs": len(tests), "summed_process_wall_seconds": sum(r["seconds"] for r in tests), "evidence": tests},
        "limitations": ["Historical development revisions; no new inference or configuration change.",
            "Inference is prompt evaluation plus token generation where SDK timing exists; loading is separate.",
            "Wall duration without token timing can include stalls, cancellation or machine suspension; it is not measured active inference.",
            "Human debugging time and model unloading were not separately timed and cannot be inferred from test log gaps.",
            "Calls per question use latest saved scenario results; model aggregates also include earlier attempts."]}
    (ARTIFACTS / "inference-performance-profile.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    sample = "2026-01-01 00:00:00,000 | INFO | atlas.performance | ollama_call model=fixture duration_s=3\nprompt_tokens=4 generated_tokens=8 load_ms=500 prompt_eval_ms=500 eval_ms=2000 request_id=test\n"
    assert summarize(list(parse_calls(sample, "fixture")))["weighted_generated_tokens_per_second"] == 4
    main()
