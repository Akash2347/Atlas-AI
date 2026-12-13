"""Real React interactions against the disposable live-validation application.

Requires optional test tooling: playwright and its headless Chromium shell.
No model, HTTP endpoint, result or browser response is mocked.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
from pathlib import Path
import time

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "artifacts" / "live-restoration"
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / "artifacts" / "browser-cache"))

from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8765")
    parser.add_argument("--scenario", choices=["excel", "mssql-top10"], default="excel")
    args = parser.parse_args()
    if args.scenario == "mssql-top10":
        selected = next(r for r in json.loads((DIRECTORY / "live-mssql-questions.json").read_text()) if r["case"] == 6)
        assert selected.get("correct"), "The actual MSSQL top-10 API answer must pass its independent oracle first"
        email = "mssql-live-validation@example.test"
    else:
        fixture = next(r for r in json.loads((DIRECTORY / "live-files.json").read_text()) if r["source"] == "xlsx")
        email = fixture["test_email"]
    checks, errors = [], []
    started = time.perf_counter()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(headless=True, args=["--disable-gpu"])
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(args.base)
            page.get_by_label("Email address").fill(email)
            page.get_by_label("Password", exact=True).fill("DisposableValidation42!")
            page.get_by_role("button", name="Log in to Atlas").click()
            expect(page.get_by_role("navigation", name="Main navigation")).to_be_visible()
            checks.append("Real login form and authenticated application")
            if args.scenario == "mssql-top10":
                page.get_by_role("button", name=selected["question"][:80], exact=True).first.click()
                expect(page.get_by_text("Verified operations and output contract", exact=True)).to_be_visible()
                table = page.locator("table").first
                expect(table.locator("tbody tr")).to_have_count(10)
                expected = selected["expected"]  # Independently calculated fixture oracle from the API harness.
                actual_columns = list(dict.fromkeys(key for row in selected["rows"] for key in row))
                for index, (location, score) in enumerate(expected):
                    cells = table.locator("tbody tr").nth(index).locator("td").all_text_contents()
                    assert len(cells) == len(actual_columns) and location in cells
                    if len(cells) > 1:
                        displayed = next(float(value.replace(",", "")) for value in cells if value != location)
                        assert abs(displayed - score) < 0.00501
                page.get_by_text("Generated SQL", exact=True).click()
                assert selected["terminal"]["result"]["sql"].strip() in page.locator("pre").inner_text()
                assert not errors, errors
                checks.extend(["Actual saved MSSQL answer renders exactly ten locations in independent rating order",
                    "Displayed ratings match the independently calculated averages within display rounding",
                    "Actual generated T-SQL and verified status are visible"])
                page.screenshot(path=str(DIRECTORY / "browser-mssql-top10.png"), full_page=True)
                evidence = {"correct": True, "checks": checks, "seconds": time.perf_counter() - started,
                    "browser": browser.version, "backend": args.base, "page_errors": errors,
                    "scope": "Real browser display of the independently verified live MSSQL top-10 answer; no repeated inference"}
                (DIRECTORY / "live-browser-mssql.json").write_text(json.dumps(evidence, indent=2))
                print(json.dumps(evidence, indent=2))
                return
            page.get_by_role("button", name="New conversation").click()
            expect(page.locator("textarea")).to_be_enabled()
            checks.append("Persisted Excel source enables chat directly after login without opening the file screen")
            offered = page.request.get(args.base + "/api/database-types")
            assert offered.ok and [entry["id"] for entry in offered.json()] == ["mssql"]
            rejected = page.request.post(args.base + "/api/databases", data={"dialect": "mysql", "label": "Unsupported fixture",
                "host": "unused", "username": "", "password": "", "database": "unused"})
            assert rejected.status == 422
            rejected = page.request.post(args.base + "/api/files", multipart={"file": {
                "name": "disabled.csv", "mimeType": "text/csv", "buffer": b"Reading\n2\n"}})
            assert rejected.status == 400
            checks.append("Real backend exposes only MSSQL and rejects MySQL connections and CSV uploads")
            page.get_by_role("navigation", name="Main navigation").get_by_role("button", name="Data sources").click()
            expect(page.get_by_text("Waveforms", exact=False).first).to_be_visible()
            checks.append("Existing Excel upload visible in source screen")
            expect(page.locator('input[type="file"]')).to_have_attribute("accept", ".xlsx,.xls")
            page.get_by_role("button", name="Add database", exact=True).click()
            dialog = page.get_by_role("dialog", name="Connect SQL database")
            assert dialog.get_by_label("Database engine").locator("option").evaluate_all("options => options.map(option => option.value)") == ["mssql"]
            expect(dialog.get_by_role("combobox", name="Authentication", exact=True)).to_have_value("windows")
            expect(dialog.get_by_label("Port", exact=True)).to_have_value("0")
            dialog.get_by_role("button", name="Close", exact=True).click()
            checks.append("Only SQL Server offered; Windows authentication and automatic port available; upload picker accepts Excel only")
            page.get_by_role("button", name="New conversation").click()
            page.locator("textarea").fill("Show all records from Waveforms")
            page.get_by_role("button", name="Send question", exact=True).click()
            expect(page.get_by_text("Verified operations and output contract", exact=True)).to_be_visible(timeout=30000)
            expect(page.locator(".rounded-tr-md")).to_have_text("Show all records from Waveforms")
            expect(page.locator("textarea")).to_be_enabled()
            table = page.locator("table").first
            expect(table.locator("tbody tr")).to_have_count(100)
            expect(page.get_by_text("Page 1 of 26", exact=False)).to_be_visible()
            expect(table.locator("tbody tr").first.locator("td").first).to_have_text("0")
            assert page.get_by_role("combobox", name="Analysis mode").count() == 0
            checks.append("Real question submission, verified answer, 100 displayed rows and no mode selector")
            page.screenshot(path=str(DIRECTORY / "browser-first-page.png"), full_page=True)
            for number in range(2, 27):
                page.get_by_role("button", name="Next", exact=True).click()
                expect(page.get_by_text(f"Page {number} of 26", exact=False)).to_be_visible()
                expect(table.locator("tbody tr").first.locator("td").first).to_have_text(f"{(number - 1) * 100:,}")
            expect(table.locator("tbody tr")).to_have_count(5)
            expect(page.get_by_role("button", name="Next", exact=True)).to_be_disabled()
            checks.append("All 26 pages reached; final five rows match sequence 2500 through 2504")
            page.screenshot(path=str(DIRECTORY / "browser-last-page.png"), full_page=True)
            page.get_by_role("button", name="Previous", exact=True).click()
            expect(page.get_by_text("Page 25 of 26", exact=False)).to_be_visible()
            expect(table.locator("tbody tr")).to_have_count(100)
            checks.append("Previous page navigation restores the correct 100 rows")
            with page.expect_download() as pending:
                page.get_by_role("link", name="Export all matching rows as CSV").click()
            exported = DIRECTORY / "browser-full-export.csv"
            pending.value.save_as(exported)
            with exported.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == 2505
            assert [int(r["Sequence"]) for r in rows] == list(range(2505))
            for index, row in enumerate(rows):
                assert (float(row["Amplitude"]) if row["Amplitude"] else None) == (None if index % 100 == 0 else index * 1.25)
            checks.append("Real browser full-result download includes all 2505 ordered rows and NULL values")
            assert not errors, errors
            evidence = {"correct": True, "checks": checks, "browser": browser.version,
                "backend": args.base, "backend_policy_verified": True,
                "seconds": time.perf_counter() - started, "page_errors": errors,
                "scope": "Real React/Excel/API interaction; no fresh Qwen or OmniSQL inference claimed"}
            (DIRECTORY / "live-browser.json").write_text(json.dumps(evidence, indent=2))
            print(json.dumps(evidence, indent=2))
        finally:
            browser.close()


if __name__ == "__main__":
    main()
