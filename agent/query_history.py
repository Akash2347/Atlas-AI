"""Append-only local query-generation audit log (disabled with ATLAS_QUERY_HISTORY=0)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading

_LOCK = threading.Lock()


def record_query(question: str, sql: str = "", *, stage: str, attempt: int = 0,
                 dialect: str | None = None, database_id: str | None = None,
                 conversation_id: str | None = None, execution_status: str | None = None,
                 error: str | None = None) -> None:
    """Store each generated/executed SQL version, including failed attempts.

    SQL can contain literal user data. Keep the history directory private.
    Database credentials and bound parameter values are never stored here.
    """
    if os.getenv("ATLAS_QUERY_HISTORY", "1").strip().lower() in {"0", "false", "off", "no"}:
        return
    try:
        path = Path(os.getenv("ATLAS_QUERY_HISTORY_FILE", "data/query_history.jsonl"))
        path.parent.mkdir(parents=True, exist_ok=True)
        item = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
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
            "execution_status": execution_status or ("success" if stage == "executed" else stage),
            "error": str(error)[:1000] if error else None,
        }
        with _LOCK:
            with path.open("a", encoding="utf-8") as file:
                file.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
    except OSError:
        # Logging must not break user queries.
        pass
