from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

import agent.gemini_qwen_pipeline as pipeline
import agent.schema_understanding as su_mod
from agent.orchestrator import DataAgent
from connectors.excel_connector import ExcelConnector
from web_api.formatters import public_schema


class SpreadsheetQwenFixture:
    """Simulates local Qwen returning table & column descriptions and captures prompts."""

    def __init__(self, *, fail_first_attempt: bool = False, use_sheet_name_key: bool = False):
        self.model = "qwen-test"
        self.calls: list[tuple[str, str]] = []
        self.fail_first_attempt = fail_first_attempt
        self.use_sheet_name_key = use_sheet_name_key
        self._attempt_count = 0

    def generate_json(self, system: str, user: str) -> dict:
        self.calls.append((system, user))
        self._attempt_count += 1
        payload = json.loads(user)

        # SchemaUnderstanding column-level call uses {"tables": {"__spreadsheet__": {"columns": ...}}}
        if "tables" in payload and "__spreadsheet__" in (payload.get("tables") or {}):
            cols = payload["tables"]["__spreadsheet__"]["columns"]
            return {
                "tables": {
                    "__spreadsheet__": {
                        "columns": {
                            col: f"Column representing {col} ({info.get('inferred_type') or info.get('type')})"
                            for col, info in cols.items()
                        }
                    }
                }
            }

        # DynamicSchemaBuilder table-level call uses {"sources": [...]}
        if self.fail_first_attempt and self._attempt_count == 1:
            raise TimeoutError("simulated transient model timeout")

        sources = payload.get("sources") or []
        hints = {}
        for src in sources:
            src_id = src["source_id"]
            sheet_name = src.get("sheet") or src_id
            table_meta = (src.get("tables") or {}).get(src_id, {})
            col_names = list((table_meta.get("columns") or {}).keys())
            desc = f"Imported sheet {sheet_name} with {len(col_names)} columns."
            if self.use_sheet_name_key:
                hints[sheet_name] = {"description": desc}
            else:
                hints[src_id] = {"tables": {src_id: {"description": desc}}}
        return {"hints": hints, "unresolved": []}


def test_csv_upload_generates_persists_and_exposes_descriptions(monkeypatch, tmp_path: Path):
    cache_path = tmp_path / "schema_cache.jsonl"
    sql_gen_path = tmp_path / "sql_generation_schema.json"
    monkeypatch.setattr(pipeline, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(cache_path))
    monkeypatch.setattr(pipeline, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))
    monkeypatch.setattr(su_mod, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(cache_path))
    monkeypatch.setattr(su_mod, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))

    csv_path = tmp_path / "revenue_report.csv"
    csv_path.write_text("order_id,region,amount\n1,North,120.5\n2,South,250.0\n", encoding="utf-8")

    sheets = ExcelConnector(csv_path).load_all()
    qwen = SpreadsheetQwenFixture()
    agent = DataAgent(excel_sources=sheets, authorization_context="user-csv")
    agent.pipeline.qwen = qwen
    agent.pipeline.schema_builder.qwen = qwen

    schema = agent.build_schema_context()
    pub = public_schema(schema)

    source_key = "revenue_report.csv::CSV"
    assert source_key in pub["excel"]
    excel_pub = pub["excel"][source_key]
    assert excel_pub["description"] == "Imported sheet CSV with 3 columns."
    assert excel_pub["columns"]["amount"]["hint"].startswith("Column representing amount")
    assert "sample_values" not in json.dumps(pub)

    # Verify representative sample values WERE passed to Qwen during enrichment
    table_call_payload = json.loads(qwen.calls[0][1])
    sent_cols = table_call_payload["sources"][0]["tables"][source_key]["columns"]
    assert sent_cols["region"]["sample_values"] == ["North", "South"]

    # Verify persisted sql_generation_schema.json has descriptions and NO raw sample values
    persisted_text = sql_gen_path.read_text(encoding="utf-8")
    assert "Imported sheet CSV with 3 columns." in persisted_text
    assert "sample_values" not in persisted_text
    assert agent.schema_understanding_status[source_key] == "ready"


def test_multisheet_excel_edge_cases_and_mixed_types(monkeypatch, tmp_path: Path):
    cache_path = tmp_path / "schema_cache.jsonl"
    sql_gen_path = tmp_path / "sql_generation_schema.json"
    monkeypatch.setattr(pipeline, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(cache_path))
    monkeypatch.setattr(pipeline, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))
    monkeypatch.setattr(su_mod, "SCHEMA_UNDERSTANDING_CACHE_PATH", str(cache_path))
    monkeypatch.setattr(su_mod, "SQL_GENERATION_SCHEMA_PATH", str(sql_gen_path))

    xlsx_path = tmp_path / "workbook.xlsx"
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        # Sheet 1: mixed types in object column
        pd.DataFrame({
            "Item\nCode": ["A1", "B2", "C3"],
            "MixedVal": [100, "Pending", 250.5],
        }).to_excel(writer, sheet_name="Orders", index=False)
        # Sheet 2: unnamed / duplicate headers
        df_unusual = pd.DataFrame([[1, "x", "y"], [2, "z", "w"]], columns=["Unnamed: 0", "Tag", "Tag"])
        df_unusual.to_excel(writer, sheet_name="RawNotes", index=False)
        # Sheet 3: completely empty sheet
        pd.DataFrame().to_excel(writer, sheet_name="EmptySheet", index=False)

    sheets = ExcelConnector(xlsx_path).load_all()
    assert set(sheets.keys()) == {
        "workbook.xlsx::Orders",
        "workbook.xlsx::RawNotes",
        "workbook.xlsx::EmptySheet",
    }
    # Control chars normalized and unnamed/duplicate headers safely disambiguated
    assert list(sheets["workbook.xlsx::Orders"].columns) == ["Item Code", "MixedVal"]
    assert list(sheets["workbook.xlsx::RawNotes"].columns) == ["column_1", "Tag", "Tag.1"]
    assert len(sheets["workbook.xlsx::EmptySheet"].columns) == 0

    # Use sheet_name key shape AND simulate transient first-attempt timeout to test retry + recovery
    qwen = SpreadsheetQwenFixture(fail_first_attempt=True, use_sheet_name_key=True)
    agent = DataAgent(excel_sources=sheets, authorization_context="user-xlsx")
    agent.pipeline.qwen = qwen
    agent.pipeline.schema_builder.qwen = qwen

    schema = agent.build_schema_context()
    pub = public_schema(schema)

    assert pub["excel"]["workbook.xlsx::Orders"]["description"] == "Imported sheet Orders with 2 columns."
    assert pub["excel"]["workbook.xlsx::RawNotes"]["description"] == "Imported sheet RawNotes with 3 columns."
    assert pub["excel"]["workbook.xlsx::Orders"]["columns"]["Item Code"]["hint"]
    assert "mixed" in schema["excel"]["workbook.xlsx::Orders"]["columns"]["MixedVal"]["inferred_type"]


def test_empty_csv_loads_without_crashing(tmp_path: Path):
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    sheets = ExcelConnector(empty_csv).load_all()
    assert "empty.csv::CSV" in sheets
    assert len(sheets["empty.csv::CSV"].columns) == 0
