"""Query-generation audit log persisted to PostgreSQL (when configured) and JSONL fallback."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading

_LOCK = threading.Lock()


def record_query(
    question: str,
    sql: str = "",
    *,
    stage: str,
    attempt: int = 0,
    dialect: str | None = None,
    database_id: str | None = None,
    conversation_id: str | None = None,
    execution_status: str | None = None,
    error: str | None = None,
    user_id: int | None = None,
    org_id: str | None = None,
    db_path: str | Path | None = None,
) -> None:
    """Store each generated/executed SQL version, including failed attempts.

    Database credentials and bound parameter values are never stored here.
    """
    if os.getenv("ATLAS_QUERY_HISTORY", "1").strip().lower() in {"0", "false", "off", "no"}:
        return

    ts = datetime.now(timezone.utc).isoformat()
    status = execution_status or ("success" if stage == "executed" else stage)
    err_text = str(error)[:1000] if error else None

    # 1. Persist to application DB query_history table (PostgreSQL or SQLite)
    if db_path is not None or os.getenv("DATABASE_URL", "").strip() or os.getenv("APP_DB_PATH", "").strip():
        try:
            from db.engine import connect as db_connect
            with (db_connect(db_path) if db_path is not None else db_connect()) as conn:
                conn.execute(
                    """
                    INSERT INTO query_history
                    (user_id, org_id, timestamp, question, conversation_id, source_id, stage, attempt, dialect, sql_text, execution_status, error)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(user_id) if user_id is not None else None,
                        str(org_id) if org_id else None,
                        ts,
                        str(question),
                        str(conversation_id) if conversation_id is not None else None,
                        str(database_id) if database_id is not None else None,
                        stage,
                        int(attempt),
                        dialect,
                        str(sql or ""),
                        status,
                        err_text,
                    ),
                )
        except Exception:
            # Query-history logging must never break user queries.
            pass

    # 2. Preserve local JSONL log compatibility
    try:
        path = Path(os.getenv("ATLAS_QUERY_HISTORY_FILE", "data/query_history.jsonl"))
        path.parent.mkdir(parents=True, exist_ok=True)
        item = {
            "user_id": int(user_id) if user_id is not None else None,
            "org_id": str(org_id) if org_id else None,
            "timestamp": ts,
            "question": str(question),
            "user_query": str(question),
            "conversation_id": conversation_id,
            "source_id": database_id,
            "stage": stage,
            "attempt": int(attempt),
            "dialect": dialect,
            "database_id": database_id,
            "sql": str(sql),
            "generated_sql": str(sql) if sql else None,
            "execution_status": status,
            "error": err_text,
        }
        with _LOCK:
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def list_user_query_history(
    user_id: int,
    *,
    org_id: str | None = None,
    limit: int = 50,
    db_path: str | Path | None = None,
) -> list[dict]:
    """Return query history strictly scoped to the authenticated employee (and org when set)."""
    from db.engine import connect as db_connect
    cap = max(1, min(200, int(limit)))
    with db_connect(db_path) as conn:
        if org_id:
            rows = conn.execute(
                """
                SELECT id, user_id, org_id, timestamp, question, conversation_id, source_id,
                       stage, attempt, dialect, sql_text, execution_status, error
                FROM query_history
                WHERE user_id = ? AND (org_id = ? OR org_id IS NULL)
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (int(user_id), str(org_id), cap),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, user_id, org_id, timestamp, question, conversation_id, source_id,
                       stage, attempt, dialect, sql_text, execution_status, error
                FROM query_history
                WHERE user_id = ?
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (int(user_id), cap),
            ).fetchall()
    return [dict(r) for r in rows]
