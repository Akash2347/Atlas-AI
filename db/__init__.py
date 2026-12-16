"""Unified SQLAlchemy database layer (PostgreSQL primary, SQLite fallback for isolated tests)."""
from db.engine import (
    DBIntegrityError,
    check_database_connectivity,
    connect,
    dispose_all_engines,
    ensure_schema,
    get_engine,
    is_postgres,
    resolve_database_url,
)
from db.models import METADATA

__all__ = [
    "DBIntegrityError",
    "METADATA",
    "check_database_connectivity",
    "connect",
    "dispose_all_engines",
    "ensure_schema",
    "get_engine",
    "is_postgres",
    "resolve_database_url",
]
