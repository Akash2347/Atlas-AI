"""Real API SQL pagination/export checks on a dedicated disposable SQLite file."""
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
import httpx


def main():
    directory = ROOT / "artifacts" / "live-restoration"
    path = directory / "large-unfamiliar-fixture.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS PacketArchive (sequence INTEGER PRIMARY KEY, channel TEXT, reading REAL)")
        if not db.execute("SELECT COUNT(*) FROM PacketArchive").fetchone()[0]:
            db.executemany("INSERT INTO PacketArchive VALUES (?,?,?)", ((i, f"Band {i % 7}", None if i % 13 == 0 else i / 8) for i in range(2505)))
        expected = db.execute("SELECT * FROM PacketArchive ORDER BY sequence").fetchall()
    with httpx.Client(base_url="http://127.0.0.1:8765", timeout=1800) as client:
        client.post("/api/auth/signup", json={"name": "SQL Snapshot Validation", "email": f"sql-pages-{uuid4().hex[:8]}@example.test", "password": "DisposableValidation42!"}).raise_for_status()
        response = client.post("/api/databases", json={"dialect": "sqlite", "label": "Disposable SQL pages", "host": "", "port": 0, "username": "", "password": "", "database": str(path)})
        response.raise_for_status()
        assert response.json()["connected"]
        started = time.perf_counter()
        response = client.post("/api/chat/ask", json={"question": "Show all records from packet archive ordered by sequence"})
        response.raise_for_status()
        terminal = next(json.loads(block.split("data: ", 1)[1]) for block in response.text.split("\n\n") if block.startswith("event: answer"))
        result = terminal["result"]
        assert result.get("verification", {}).get("status") == "VERIFIED", result
        assert result["total_row_count"] == 2505 and len(result["rows"]) == 100 and not result["truncated"]
        identifier = result["result_id"]
        pages = []
        for page in range(1, 27):
            data = client.get(f"/api/results/{identifier}?page={page}").json()
            pages.extend(tuple(row[c] for c in result["rows"][0]) for row in data["rows"])
        assert pages == expected
        exported = list(csv.DictReader(io.StringIO(client.get(f"/api/results/{identifier}/export").text)))
        assert len(exported) == len(expected)
        for row, (sequence, channel, reading) in zip(exported, expected):
            assert int(row["sequence"]) == sequence and row["channel"] == channel
            assert (float(row["reading"]) if row["reading"] else None) == reading
        evidence = {"correct": True, "elapsed_seconds": time.perf_counter() - started,
            "total_rows": 2505, "pages": 26, "export_rows": len(exported), "result": result}
        (directory / "live-large-sql.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in evidence.items() if k != "result"}), flush=True)


if __name__ == "__main__":
    main()
