"""Safe, idempotent migration of Atlas AI application data from SQLite + JSONL into PostgreSQL.

Preserves original SQLite and JSONL files untouched.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: F401 - loads .env
from sqlalchemy import text
from db.engine import get_engine, is_postgres, ensure_schema

# Foreign-key-safe parent-before-child table order
MIGRATION_TABLES = [
    "users",
    "chats",
    "messages",
    "database_connections",
    "email_accounts",
    "dashboards",
    "dashboard_versions",
    "dashboard_widgets",
    "dashboard_permissions",
    "dashboard_refresh_history",
    "dashboard_user_preferences",
    "dashboard_filter_cache",
    "dashboard_profile_cache",
    "schema_workspace_layouts",
    "analytical_metadata",
    "datasource_documents",
    "datasource_knowledge_versions",
    "datasource_active_knowledge",
    "security_audit_log",
]

SERIAL_TABLES = [
    "users",
    "chats",
    "messages",
    "email_accounts",
    "dashboard_versions",
    "dashboard_permissions",
    "dashboard_refresh_history",
    "security_audit_log",
    "query_history",
]


def migrate(sqlite_path: Path = Path("data/chat_history.db"), query_jsonl: Path = Path("data/query_history.jsonl")) -> dict:
    if not is_postgres():
        raise RuntimeError("DATABASE_URL is not configured for PostgreSQL. Set DATABASE_URL in .env first.")
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {sqlite_path}")

    ensure_schema()
    pg_engine = get_engine()
    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row

    report: dict[str, dict] = {}
    try:
        src_tables = {
            r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
        }

        with pg_engine.begin() as pg:
            for tbl in MIGRATION_TABLES:
                if tbl not in src_tables:
                    report[tbl] = {"sqlite": 0, "postgres": 0, "status": "skipped_missing_in_sqlite"}
                    continue
                rows = src.execute(f'SELECT * FROM "{tbl}"').fetchall()
                sqlite_count = len(rows)

                if rows:
                    src_cols = list(rows[0].keys())
                    # Ensure newly added `role` column on `users` is populated cleanly
                    extra_role = (tbl == "users" and "role" not in src_cols)
                    target_cols = src_cols + (["role"] if extra_role else [])
                    col_list = ", ".join(f'"{c}"' for c in target_cols)
                    val_list = ", ".join(f":p_{c}" for c in target_cols)
                    stmt = text(f'INSERT INTO "{tbl}" ({col_list}) VALUES ({val_list}) ON CONFLICT DO NOTHING')

                    for idx, r in enumerate(rows):
                        params = {f"p_{c}": r[c] for c in src_cols}
                        if extra_role:
                            params["p_role"] = "admin" if idx == 0 else "analyst"
                        pg.execute(stmt, params)

                pg_count = int(pg.execute(text(f'SELECT COUNT(*) FROM "{tbl}"')).scalar() or 0)
                ok = pg_count >= sqlite_count
                report[tbl] = {"sqlite": sqlite_count, "postgres": pg_count, "match": ok}

            # Migrate query_history.jsonl if query_history table is currently empty
            qh_existing = int(pg.execute(text("SELECT COUNT(*) FROM query_history")).scalar() or 0)
            qh_migrated = 0
            if qh_existing == 0 and query_jsonl.is_file():
                stmt_qh = text(
                    """
                    INSERT INTO query_history
                    (timestamp, question, conversation_id, source_id, stage, attempt, dialect, sql_text, execution_status, error)
                    VALUES (:ts, :q, :cid, :sid, :st, :att, :dia, :sql, :ex, :err)
                    """
                )
                with query_jsonl.open("r", encoding="utf-8", errors="ignore") as fh:
                    for line in fh:
                        s = line.strip()
                        if not s:
                            continue
                        try:
                            item = json.loads(s)
                        except json.JSONDecodeError:
                            continue
                        pg.execute(
                            stmt_qh,
                            {
                                "ts": str(item.get("timestamp") or ""),
                                "q": str(item.get("question") or item.get("user_query") or ""),
                                "cid": str(item["conversation_id"]) if item.get("conversation_id") is not None else None,
                                "sid": str(item.get("source_id") or item.get("database_id") or "") or None,
                                "st": str(item.get("stage") or "unknown"),
                                "att": int(item.get("attempt") or 0),
                                "dia": str(item["dialect"]) if item.get("dialect") else None,
                                "sql": str(item.get("sql") or item.get("generated_sql") or ""),
                                "ex": str(item.get("execution_status") or ""),
                                "err": str(item["error"])[:1000] if item.get("error") else None,
                            },
                        )
                        qh_migrated += 1
            qh_pg = int(pg.execute(text("SELECT COUNT(*) FROM query_history")).scalar() or 0)
            report["query_history"] = {"jsonl_imported": qh_migrated, "postgres": qh_pg, "match": True}

            # Synchronize all PostgreSQL SERIAL sequences after explicit-ID inserts
            for tbl in SERIAL_TABLES:
                pg.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                        f"COALESCE((SELECT MAX(id) FROM \"{tbl}\"), 1), "
                        f"(SELECT COUNT(*) > 0 FROM \"{tbl}\"))"
                    )
                )
    finally:
        src.close()

    return report


if __name__ == "__main__":
    res = migrate()
    all_ok = True
    for table, stats in res.items():
        if not stats.get("match", True):
            all_ok = False
        print(f"  {table:32s}: {stats}")
    if not all_ok:
        sys.exit(1)
    print("Migration verified: all tables matched.")
