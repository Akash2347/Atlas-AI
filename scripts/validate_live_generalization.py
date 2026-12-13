"""Unfamiliar schemas, paraphrases, keys, NULLs and ambiguity over the real API."""
import argparse
import io
import json
from pathlib import Path
import sqlite3
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
import pandas as pd
from scripts.live_test_plan import applicable_cases

DIRECTORY = ROOT / "artifacts" / "live-restoration"


def account(client):
    client.post("/api/auth/signup", json={"name": "Generalization Validation", "email": f"general-{uuid4().hex[:10]}@example.test", "password": "DisposableValidation42!"}).raise_for_status()


def ask(client, question):
    started = time.perf_counter()
    response = client.post("/api/chat/ask", json={"question": question})
    response.raise_for_status()
    for block in response.text.split("\n\n"):
        if block.startswith(("event: answer", "event: error")):
            payload = json.loads(block.split("data: ", 1)[1])
            return payload, time.perf_counter() - started
    raise AssertionError("No terminal event: " + response.text[-1000:])


def relational_reference():
    """Independent synthetic oracle; never registered as an active source."""
    path = DIRECTORY / "composite-relational-fixture.db"
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE IF NOT EXISTS Segments (code TEXT NOT NULL PRIMARY KEY, label TEXT); CREATE TABLE IF NOT EXISTS Measurements (unit TEXT NOT NULL REFERENCES Segments(code), tick INTEGER NOT NULL, observed REAL, PRIMARY KEY(unit,tick)); CREATE TABLE IF NOT EXISTS UnrelatedValues (entry INTEGER PRIMARY KEY, amount REAL);")
        if not db.execute("SELECT COUNT(*) FROM Segments").fetchone()[0]:
            db.executemany("INSERT INTO Segments VALUES (?,?)", [("A", "Alpha"), ("B", "Beta")])
            db.executemany("INSERT INTO Measurements VALUES (?,?,?)", [(unit, tick, tick / 2) for unit in ("B", "A") for tick in (3, 1, 2)])
            db.execute("INSERT INTO UnrelatedValues VALUES (1,42)")
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", default="33,35,36")
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--stop-on-failure", action="store_true")
    args = parser.parse_args()
    selected = applicable_cases(int(v) for v in args.cases.split(","))
    if not selected:
        return
    report = DIRECTORY / "live-generalization-supported.json"
    records = json.loads(report.read_text()) if report.exists() else []
    def record(number, question, source, check, terminal, elapsed):
        result = terminal.get("result", {})
        correct = bool(check(result))
        entry = {"case": number, "question": question, "source": source, "correct": correct,
            "elapsed_seconds": elapsed, "terminal": terminal}
        records[:] = [r for r in records if r["case"] != number] + [entry]
        report.write_text(json.dumps(records, indent=2), encoding="utf8")
        print(json.dumps({k: v for k, v in entry.items() if k != "terminal"}), flush=True)
        if args.stop_on_failure and not correct:
            raise SystemExit(1)
    def verified(result):
        return result.get("verification", {}).get("status") == "VERIFIED"
    with httpx.Client(base_url=args.base, timeout=1800) as client:
        account(client)
        magnitudes = [None, 4, 8, 12, None, 20]
        content = io.BytesIO()
        pd.DataFrame({"Pulse": range(6), "Magnitude": magnitudes}).to_excel(content, index=False, sheet_name="Readings")
        client.post("/api/files", files={"file": ("FluxReadouts.xlsx", content.getvalue())}).raise_for_status()
        cases = [
            (31, "Calculate sum of Magnitude from FluxReadouts", lambda r: verified(r) and list(r["rows"][0].values()) == [44]),
            (33, "Display all entries in flux readouts", lambda r: verified(r) and [row["Pulse"] for row in r["rows"]] == list(range(6))),
            (35, "Show first 4 records from FluxReadouts", lambda r: verified(r) and len(r["rows"]) == 4 and any("no guaranteed order" in s for s in r["assumptions"])),
            (38, "Calculate sum of Magnitude from FluxReadouts; count rows in FluxReadouts", lambda r: verified(r) and sorted(r["rows"][0].values()) == [6, 44]),
            (39, "Calculate average of Magnitude from FluxReadouts", lambda r: verified(r) and list(r["rows"][0].values()) == [11]),
        ]
        for number, question, check in cases:
            if number in selected:
                print(f"START generalization case={number}", flush=True)
                terminal, elapsed = ask(client, question)
                record(number, question, "Excel (.xlsx)", check, terminal, elapsed)
    if 36 in selected:
        with httpx.Client(base_url=args.base, timeout=60) as client:
            account(client)
            content = io.BytesIO()
            pd.DataFrame({"Field": [1, 2]}).to_excel(content, index=False)
            for _ in range(2):
                client.post("/api/files", files={"file": ("Duplicated.xlsx", content.getvalue())}).raise_for_status()
            question = "Show first 1 records from Duplicated"
            terminal, elapsed = ask(client, question)
            record(36, question, "Excel (.xlsx)", lambda r: bool(r.get("clarification")) and not r.get("rows"), terminal, elapsed)
    if selected & {32, 34, 37}:
        path = relational_reference()
        with sqlite3.connect(path) as db:
            expected = db.execute("SELECT * FROM Measurements ORDER BY unit,tick LIMIT 4").fetchall()
        with httpx.Client(base_url=args.base, timeout=1800) as client:
            account(client)
            fixture = json.loads((DIRECTORY / "mssql-generalization-fixture.json").read_text())
            response = client.post("/api/databases", json={"dialect": "mssql", "label": "Disposable unrelated and composite schema", "username": "", "password": "", **fixture})
            response.raise_for_status()
            assert response.json()["connected"]
            cases = [
                (32, "How many records are in Segments?", lambda r: verified(r) and list(r["rows"][0].values()) == [2]),
                (34, "Show first 4 records from Measurements", lambda r: verified(r) and [tuple(row[c] for c in ("unit", "tick", "observed")) for row in r["rows"]] == expected),
                (37, "Show labels from Segments alongside amounts from UnrelatedValues", lambda r: bool(r.get("clarification")) and not r.get("rows")),
            ]
            for number, question, check in cases:
                if number in selected:
                    print(f"START generalization case={number}", flush=True)
                    terminal, elapsed = ask(client, question)
                    record(number, question, "MSSQL", check, terminal, elapsed)


if __name__ == "__main__":
    main()
