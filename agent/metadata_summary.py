"""Deterministic overview of currently connected data sources.

Only verified metadata is displayed. No model calls, database queries or row data.
"""
from __future__ import annotations


def summarize_connected_sources(schema: dict, max_chars: int = 8000) -> str:
    databases = (schema.get("sql") or {}).get("databases") or {}
    spreadsheets = schema.get("excel") or {}
    if not databases and not spreadsheets:
        return "No data sources are connected. Connect a database or upload a file first."

    lines = [f"Connected data sources: {len(databases)} SQL database(s), "
             f"{len(spreadsheets)} spreadsheet/CSV source(s)."]
    for db_id, db in databases.items():
        tables = db.get("tables") or {}
        name = str(db.get("label") or db.get("database_name") or db_id)
        dialect = str(db.get("dialect") or "SQL")
        lines.append(f"\nDatabase: {name} ({dialect}) — {len(tables)} table(s)")
        for table_name, table in tables.items():
            columns = table.get("columns") or {}
            description = ", ".join(
                f"{col} ({info.get('type', 'unknown') if isinstance(info, dict) else info})"
                for col, info in columns.items()
            )
            lines.append(f"  {table_name}: {len(columns)} column(s) — {description or 'none'}")
        relationships = db.get("relationships") or []
        lines.append(f"  Verified relationships: {len(relationships)}")
    for name, metadata in spreadsheets.items():
        columns = metadata.get("columns") or {}
        description = ", ".join(
            f"{col} ({info.get('type', 'unknown') if isinstance(info, dict) else info})"
            for col, info in columns.items()
        )
        lines.append(f"\nFile/sheet: {name} — {len(columns)} column(s) — {description or 'none'}")

    answer = "\n".join(lines)
    if len(answer) > max_chars:
        answer = answer[:max_chars].rsplit("\n", 1)[0] + "\n… More metadata is available in the schema explorer."
    return answer
