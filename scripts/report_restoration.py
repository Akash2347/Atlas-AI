"""Build a factual live-validation table; absent evidence remains explicitly unrun."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.live_test_plan import APPLICABLE_TESTS, SKIPPED_TESTS, SKIPPED_DESCRIPTIONS
DIRECTORY = ROOT / "artifacts" / "live-restoration"


def main():
    lines = ["# Live restoration evidence", "", "These are real authenticated API calls. Expected answers come from independent fixture calculations. A verified query is counted as failed when its answer differs. Earlier failed attempts remain in validation logs; rows below use each harness's most recently saved result. Measurements from different development revisions are not a controlled latency benchmark.", "",
        "| Case | Question | Source | Selected tables | Planning | SQL generation | Validation | Execution | Answer correctness | Seconds | Result |",
        "|---|---|---|---|---|---|---|---|---|---:|---|"]
    evidence = []
    for filename in ("live-sqlite-questions.json", "live-mysql-questions.json", "live-mssql-questions.json", "live-generalization.json", "live-generalization-supported.json"):
        path = DIRECTORY / filename
        if path.exists():
            evidence.extend(json.loads(path.read_text(encoding="utf8")))
    observed = set()
    passing = {r["case"] for r in evidence if r.get("correct") is True} & APPLICABLE_TESTS
    lines[4:4] = [f"**{len(passing)}/{len(APPLICABLE_TESTS)} applicable scenarios have historical passing live evidence.** Correct clarifications count as passes. A pass on one source does not establish support on every backend. Results span development revisions.", ""]
    supported = set()
    for filename in ("live-mssql-questions.json", "live-generalization-supported.json"):
        path = DIRECTORY / filename
        if path.exists():
            supported.update(r["case"] for r in json.loads(path.read_text()) if r.get("correct"))
    files = DIRECTORY / "live-files.json"
    if files.exists() and any(r.get("correct") and r.get("source") in {"xlsx", "xls"} for r in json.loads(files.read_text())):
        supported.add(40)  # Scenario 40 is pagination/full export; formats share one scenario ID.
    supported &= APPLICABLE_TESTS
    lines[6:6] = [f"**MSSQL/Excel-only rollout: {len(supported)}/{len(APPLICABLE_TESTS)} applicable scenario IDs have fresh supported-source evidence:** " + ", ".join(map(str, sorted(supported))) + ". This includes correct clarifications and Excel pagination/export (scenario 40); historical MySQL/CSV/SQLite runs do not count toward this rollout.", "",
        "**37 applicable tests; 3 explicitly skipped.** Earlier evidence for skipped cases is preserved in the raw reports and excluded from the active totals.", "",
        "| Skipped test | Scenario | Status |", "|---|---|---|"] + [
            f"| {number} | {SKIPPED_DESCRIPTIONS[number]} | {status} |" for number, status in SKIPPED_TESTS.items()] + [""]
    for record in sorted(evidence, key=lambda r: (r["case"], r.get("backend", r.get("source", "")))):
        number = record["case"]
        if number not in APPLICABLE_TESTS:
            continue
        observed.add(number)
        result = (record.get("terminal") or {}).get("result", {})
        metrics = result.get("performance", {})
        audit = record.get("audit", {})
        plan = audit.get("plan", {}) or {}
        if not plan.get("nodes"):
            plan = ((audit.get("private_result", {}) or {}).get("analysis_audit", {}) or {}).get("last_plan", {}) or {}
        tables = sorted({n["source"]["table"] for n in plan.get("nodes", []) if n.get("source")})
        if not tables:
            tables = sorted({p.get("table", "") for p in result.get("provenance", [])})
        status = result.get("verification", {}).get("status", "No verified result")
        clarification = bool(result.get("clarification"))
        execution = "Not executed (clarification)" if clarification else "Executed" if result.get("result_id") else "Not executed"
        correct = record.get("correct") is True
        sql = metrics.get("sql_generation_strategy", "Dataframe" if str(record.get("source", "")).lower() in {"csv", "xlsx"} else "Not reached")
        values = [number, record["question"], record.get("backend", record.get("source", "")), ", ".join(tables) or "—",
            metrics.get("planning_strategy", "—"), sql, status, execution,
            "Correct clarification" if correct and clarification else "Correct" if correct else "Failed / no correct answer",
            f"{record['elapsed_seconds']:.3f}", "PASS" if correct else "FAIL"]
        lines.append("| " + " | ".join(str(v).replace("|", "\\|").replace("\n", " ") for v in values) + " |")
    for number in sorted(APPLICABLE_TESTS - observed):
        lines.append(f"| {number} | Not yet completed by live harness | — | — | — | — | Unverified | Unverified | Unverified | — | NOT RUN |")
    lines += ["", "## Stage timings and model calls", "", "Times below are seconds. Queue time is separated from model wall time; SDK durations are converted from nanoseconds. No result rows are cached: reuse refers to plans and compilation artifacts.", "",
        "| Case/source | Qwen calls | SQL calls | Cache hits | Loading | Prompt evaluation | Token generation | Model wall | Model queue | SQL/dataframe execution | HTTP + oracle/pages |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for record in sorted(evidence, key=lambda r: (r["case"], r.get("backend", r.get("source", "")))):
        if record["case"] not in APPLICABLE_TESTS:
            continue
        result = (record.get("terminal") or {}).get("result", {})
        m = result.get("performance", {})
        samples = m.get("model_metrics", [])
        def duration(key):
            available = [s[key] for s in samples if s.get(key) is not None]
            return f"{sum(available) / 1e9:.3f}" if available else "unavailable"
        label = f"{record['case']} / {record.get('backend', record.get('source', ''))}"
        row = [label, m.get("reasoning_model_calls", "—"), m.get("sql_generation_calls", "—"), m.get("cache_hits", "—"),
            duration("load_duration"), duration("prompt_eval_duration"), duration("eval_duration"),
            f"{m.get('model_seconds', 0):.3f}", f"{m.get('stages', {}).get('model_queue', 0):.3f}",
            f"{m.get('execution_seconds', 0):.3f}", f"{record['elapsed_seconds']:.3f}"]
        lines.append("| " + " | ".join(map(str, row)) + " |")
    replay = DIRECTORY / "offline-repaired-candidates.json"
    if replay.exists():
        lines += ["", "## Captured-plan SQL checks (not live API passes)", "",
            "These reuse previously captured real-model proposals, apply local repairs and execute deterministic SQL against the disposable fixture. Expected answers use independent reference queries. No new model inference is claimed; these checks do not increase the mandatory live count.", "",
            "| Case | Repairs | Compilation + verification (s) | SQL execution + verification (s) | Correct |",
            "|---|---:|---:|---:|---|"]
        for row in json.loads(replay.read_text(encoding="utf8")):
            lines.append(f"| {row['case']} | {row['repairs']} | {row['compile_and_verify_seconds']:.3f} | {row['execute_and_verify_seconds']:.3f} | {row['correct']} |")
    for browser in (DIRECTORY / "live-browser.json", DIRECTORY / "live-browser-mssql.json"):
        if not browser.exists():
            continue
        checked = json.loads(browser.read_text())
        lines += ["", "## Real React browser checks", "",
                  f"Chromium {checked['browser']}: {checked['seconds']:.3f}s; passed: {checked['correct']}; JavaScript errors: {len(checked['page_errors'])}.", ""]
        lines += ["- " + check for check in checked["checks"]]
        lines += ["", checked["scope"] + ". These checks do not add new mandatory scenario IDs."]
    mssql = DIRECTORY / "mssql-connector-checks.json"
    if mssql.exists():
        checked = json.loads(mssql.read_text())
        lines += ["", "## Real SQL Server supplemental checks", "",
                  "These are actual SQL Server executions using deterministic or previously captured verified IR. They do not claim fresh Qwen/OmniSQL/API inference or add mandatory live scenario IDs.", "",
                  "| Check | Correct | Seconds |", "|---|---|---:|"]
        lines += [f"| {r.get('question', r.get('check'))} | {r['correct']} | {r['seconds']:.3f} |" for r in checked]
    lines += ["", "Full traces and independent expected values are in `artifacts/live-restoration/`. The Excel-format 2505-row export checks are in `live-files.json`; historical SQL checks are in `live-large-sql.json`. Use the supported-source totals above for current acceptance; historical MySQL/CSV/SQLite results do not establish acceptance for the MSSQL/Excel policy. Earlier failures remain visible as historical evidence. Passing scenarios cover the stated fixtures and do not prove every natural-language interpretation or operation. Final regression results and remaining limits are in `ARCHITECTURE_RESTORATION.md`.", ""]
    output = ROOT / "docs" / "RESTORATION_LIVE_RESULTS.md"
    output.write_text("\n".join(lines), encoding="utf8")
    print(f"Preserved {len(evidence)} measured records; {len(APPLICABLE_TESTS)} applicable scenarios, {len(SKIPPED_TESTS)} user-requested skips; {len(APPLICABLE_TESTS - observed)} applicable scenarios lack completed live evidence.")


if __name__ == "__main__":
    main()
