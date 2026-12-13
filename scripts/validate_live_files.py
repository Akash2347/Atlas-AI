"""Real HTTP XLSX/XLS pagination/export checks; retain historical file evidence."""
import csv
import io
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
import pandas as pd


def main():
    directory = ROOT / "artifacts" / "live-restoration"
    email = f"files-{uuid4().hex[:8]}@example.test"
    expected = [{"Sequence": i, "Amplitude": None if i % 100 == 0 else i * 1.25} for i in range(2505)]
    frame = pd.DataFrame(expected)
    report = directory / "live-files.json"
    results = json.loads(report.read_text()) if report.exists() else []
    for extension in ("xlsx", "xls"):
        with httpx.Client(base_url="http://127.0.0.1:8765", timeout=60) as client:
            current_email = extension + "-" + email
            client.post("/api/auth/signup", json={"name": "File Validation", "email": current_email, "password": "DisposableValidation42!"}).raise_for_status()
            if extension == "xlsx":
                stream = io.BytesIO()
                frame.to_excel(stream, index=False, sheet_name="Signals")
                content = stream.getvalue()
            else:
                import xlwt  # Optional fixture writer, not a runtime dependency.
                workbook = xlwt.Workbook()
                sheet = workbook.add_sheet("Signals")
                for column, name in enumerate(frame.columns):
                    sheet.write(0, column, name)
                for index, row in enumerate(expected, start=1):
                    for column, value in enumerate(row.values()):
                        if value is not None:
                            sheet.write(index, column, value)
                stream = io.BytesIO()
                workbook.save(stream)
                content = stream.getvalue()
            client.post("/api/files", files={"file": ("Waveforms." + extension, content)}).raise_for_status()
            started = time.perf_counter()
            response = client.post("/api/chat/ask", json={"question": "Show all records from Waveforms"})
            response.raise_for_status()
            answer = None
            for event in response.text.split("\n\n"):
                if event.startswith("event: answer"):
                    answer = json.loads(event.split("data: ", 1)[1])
            assert answer is not None, response.text
            result = answer["result"]
            assert result["total_row_count"] == 2505 and len(result["rows"]) == 100
            assert not result["truncated"] and result["verification"]["status"] == "VERIFIED"
            assert result["performance"]["model_calls"] == 0
            identifier = result["result_id"]
            last = client.get(f"/api/results/{identifier}?page=26").json()
            assert [r["Sequence"] for r in last["rows"]] == list(range(2500, 2505))
            exported = list(csv.DictReader(io.StringIO(client.get(f"/api/results/{identifier}/export").text)))
            assert len(exported) == 2505
            for actual, wanted in zip(exported, expected):
                assert int(actual["Sequence"]) == wanted["Sequence"]
                assert (float(actual["Amplitude"]) if actual["Amplitude"] else None) == wanted["Amplitude"]
            preview = client.post("/api/chat/ask", json={"question": "Show first 10 records from Waveforms"})
            assert '"row_count": 10' in preview.text and "no guaranteed order" in preview.text
            results = [r for r in results if r["source"] != extension]
            results.append({"source": extension, "correct": True, "total_rows": 2505, "page_rows": 100, "last_page_rows": 5,
                "exported_rows": len(exported), "seconds": time.perf_counter() - started, "model_calls": 0,
                "test_email": current_email, "result_id": identifier})
            print(json.dumps(results[-1]), flush=True)
    report.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
