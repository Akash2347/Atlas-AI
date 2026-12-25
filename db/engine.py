"""Pooled SQLAlchemy engine registry and thin DB-API compatibility adapter for PostgreSQL & SQLite."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError as SAIntegrityError, OperationalError as SAOperationalError
from urllib.parse import urlparse

from config import DB_MAX_OVERFLOW, DB_PATH, DB_POOL_RECYCLE, DB_POOL_SIZE, DB_POOL_TIMEOUT
from db.models import METADATA

_ENGINES: dict[str, Engine] = {}
_ENGINES_LOCK = threading.RLock()


@dataclass(frozen=True)
class RLSContext:
    """Transaction-scoped PostgreSQL Row-Level Security identity context.

    On PostgreSQL (migration 0006+), identity is cryptographically sealed inside the
    database via `atlas_security.*` SECURITY DEFINER functions bound to
    `(pg_backend_pid(), transaction_timestamp())`:
      - `is_system=True`                           -> `atlas_security.establish_system_context()`
                                                      (restricted to atlas_admin / atlas_migrator)
      - `worker_job_id` & `worker_job_token_hash`  -> `atlas_security.establish_worker_job_context(job_id, token_hash)`
                                                      (job-scoped worker authorization; non-admin, non-system)
      - `session_token_hash != ""`                 -> `atlas_security.establish_user_context(token_hash)`
                                                      (PostgreSQL verifies user_sessions JOIN users directly)
      - otherwise / None                           -> `atlas_security.clear_context()` (strict fail-closed)
    """
    org_id: str = ""
    user_id: int = 0
    is_admin: bool = False
    is_system: bool = False
    session_token_hash: str = ""
    worker_job_id: str = ""
    worker_job_token_hash: str = ""


_RLS_CONTEXT: ContextVar[RLSContext | None] = ContextVar("atlas_db_rls_context", default=None)


def get_current_rls_context() -> RLSContext | None:
    """Return the active transaction RLS context for the current task/thread, or None if unset."""
    return _RLS_CONTEXT.get()


@contextmanager
def db_rls_context(
    *,
    org_id: str | None = None,
    user_id: int | None = None,
    is_admin: bool = False,
    is_system: bool = False,
    session_token_hash: str | None = None,
    worker_job_id: str | None = None,
    worker_job_token_hash: str | None = None,
) -> Iterator[RLSContext]:
    """Bind transaction-scoped PostgreSQL RLS identity for the duration of this block."""
    ctx = RLSContext(
        org_id=str(org_id or "").strip(),
        user_id=int(user_id) if user_id is not None else 0,
        is_admin=bool(is_admin),
        is_system=bool(is_system),
        session_token_hash=str(session_token_hash or "").strip(),
        worker_job_id=str(worker_job_id or "").strip(),
        worker_job_token_hash=str(worker_job_token_hash or "").strip(),
    )
    token = _RLS_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        try:
            _RLS_CONTEXT.reset(token)
        except ValueError:
            _RLS_CONTEXT.set(None)


@contextmanager
def db_worker_job_context(job_id: str, job_token_hash: str) -> Iterator[RLSContext]:
    """Bind a cryptographically authorized, job-scoped background worker RLS context."""
    with db_rls_context(worker_job_id=job_id, worker_job_token_hash=job_token_hash) as ctx:
        yield ctx


@contextmanager
def db_system_context() -> Iterator[RLSContext]:
    """Explicit narrow system context for admin/migration tasks (prohibited for atlas_runtime/atlas_worker)."""
    with db_rls_context(is_system=True) as ctx:
        yield ctx


_SQL_CLEAR_RLS_CTX = text("SELECT atlas_security.clear_context()")
_SQL_ESTABLISH_SYSTEM_CTX = text("SELECT atlas_security.establish_system_context()")
_SQL_ESTABLISH_USER_CTX = text("SELECT atlas_security.establish_user_context(:token_hash)")
_SQL_ESTABLISH_WORKER_JOB_CTX = text("SELECT atlas_security.establish_worker_job_context(:job_id, :token_hash)")


def _apply_rls_context_to_tx(sa_conn, ctx: RLSContext | None = None) -> None:
    """Establish cryptographically sealed transaction-local RLS identity on PostgreSQL.

    Calls database-enforced `atlas_security.*` SECURITY DEFINER functions rather than
    raw `SET LOCAL app.*` settings, preventing runtime/worker sessions from forging
    identities or elevating privileges. When no context is bound (`ctx is None`), clears
    context so PostgreSQL RLS always fails closed and pooled connections cannot leak.
    """
    if sa_conn.dialect.name != "postgresql":
        return
    eff = ctx if ctx is not None else _RLS_CONTEXT.get()
    if eff is None:
        sa_conn.execute(_SQL_CLEAR_RLS_CTX)
    elif eff.is_system:
        sa_conn.execute(_SQL_ESTABLISH_SYSTEM_CTX)
    elif eff.worker_job_id and eff.worker_job_token_hash:
        sa_conn.execute(
            _SQL_ESTABLISH_WORKER_JOB_CTX,
            {"job_id": eff.worker_job_id, "token_hash": eff.worker_job_token_hash},
        )
    elif eff.session_token_hash:
        sa_conn.execute(_SQL_ESTABLISH_USER_CTX, {"token_hash": eff.session_token_hash})
    else:
        sa_conn.execute(_SQL_CLEAR_RLS_CTX)


def resolve_worker_database_url() -> str:
    """Resolve dedicated WORKER_DATABASE_URL (atlas_worker) if configured, else default DB URL."""
    w_url = os.getenv("WORKER_DATABASE_URL", "").strip()
    if w_url:
        return _normalize_pg_url(w_url)
    return resolve_database_url()


def get_worker_engine() -> Engine:
    """Return pooled SQLAlchemy engine bound to the dedicated atlas_worker role when configured."""
    return get_engine(resolve_worker_database_url())


def resolve_admin_database_url(target: str | Path | None = None) -> str:
    """Resolve dedicated ADMIN_DATABASE_URL (atlas_admin) for explicit admin operations."""
    a_url = os.getenv("ADMIN_DATABASE_URL", "").strip()
    if a_url and (target is None or is_postgres(target)):
        return _normalize_pg_url(a_url)
    return resolve_database_url(target)


def get_admin_engine(target: str | Path | None = None) -> Engine:
    """Return pooled SQLAlchemy engine bound to the dedicated atlas_admin role when configured."""
    return get_engine(resolve_admin_database_url(target))


def connect_admin(target: str | Path | None = None) -> "PooledConnection":
    """Open a pooled connection using the authorized atlas_admin engine with system RLS context."""
    return PooledConnection(get_admin_engine(target), rls_context=RLSContext(is_system=True))


def connect_worker(job_id: str, job_token_hash: str) -> "PooledConnection":
    """Open a pooled connection using the atlas_worker engine bound to a verified job token."""
    return PooledConnection(
        get_worker_engine(),
        rls_context=RLSContext(worker_job_id=job_id, worker_job_token_hash=job_token_hash),
    )

# Tables with integer SERIAL/AUTOINCREMENT `id` columns that callers read via cursor.lastrowid
_SERIAL_ID_TABLES = frozenset({
    "users", "chats", "messages", "email_accounts",
    "dashboard_versions", "dashboard_permissions", "dashboard_refresh_history",
    "security_audit_log", "query_history",
})


class DBIntegrityError(Exception):
    """Dialect-agnostic unique / foreign-key constraint violation."""


class DatabaseStartupError(RuntimeError):
    """Sanitized database initialization error that never leaks credentials."""


def _describe_target_safely(url: str) -> str:
    """Return a credential-free target description (e.g. 'postgresql user=atlas_app host=localhost:5432 db=atlas_ai')."""
    if not url.startswith(("postgresql", "postgres://")):
        return "sqlite"
    u = urlparse(url)
    host = u.hostname or "localhost"
    port = u.port or 5432
    db = (u.path or "").lstrip("/") or "<unset>"
    user = u.username or "<unset>"
    return f"postgresql user={user} host={host}:{port} db={db}"


def _format_startup_error(url: str, exc: Exception) -> DatabaseStartupError:
    target_desc = _describe_target_safely(url)
    msg_low = str(exc).lower()
    if "password authentication failed" in msg_low or "authentication failed" in msg_low:
        return DatabaseStartupError(
            f"Database startup failed: PostgreSQL password authentication failed ({target_desc}). "
            "Verify that the DATABASE_URL password in .env matches the PostgreSQL role password "
            "(and URL-encode special characters like @, #, :, % if present)."
        )
    if "does not exist" in msg_low:
        return DatabaseStartupError(
            f"Database startup failed: target database or role does not exist ({target_desc})."
        )
    return DatabaseStartupError(
        f"Database startup failed: could not connect to {target_desc}. "
        "Verify the database service is running and reachable."
    )


def _normalize_pg_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def resolve_database_url(target: str | Path | None = None) -> str:
    """Resolve target to a SQLAlchemy URL.

    - Explicit PostgreSQL URL -> PostgreSQL (psycopg3)
    - Explicit non-default SQLite path (e.g. pytest tmp_path) -> SQLite
    - Default / None / APP_DB_PATH -> DATABASE_URL from env if set, else SQLite APP_DB_PATH
    """
    env_url = os.getenv("DATABASE_URL", "").strip()
    if target is None or str(target).strip() == "":
        if env_url:
            return _normalize_pg_url(env_url)
        p = Path(DB_PATH).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{p.as_posix()}"

    raw = str(target).strip()
    if raw.startswith(("postgresql", "postgres://")):
        return _normalize_pg_url(raw)
    if raw.startswith("sqlite:"):
        return raw

    # If caller passed the default DB_PATH and DATABASE_URL is configured, use PostgreSQL!
    default_norm = Path(DB_PATH).resolve()
    try:
        passed_norm = Path(raw).resolve()
    except OSError:
        passed_norm = None
    if env_url and passed_norm == default_norm:
        return _normalize_pg_url(env_url)

    p = Path(raw).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{p.as_posix()}"


def is_postgres(target: str | Path | None = None) -> bool:
    return resolve_database_url(target).startswith("postgresql")


def get_engine(target: str | Path | None = None) -> Engine:
    url = resolve_database_url(target)
    with _ENGINES_LOCK:
        eng = _ENGINES.get(url)
        if eng is not None:
            return eng
        if url.startswith("postgresql"):
            eng = create_engine(
                url,
                connect_args={"connect_timeout": 10},
                pool_size=DB_POOL_SIZE,
                max_overflow=DB_MAX_OVERFLOW,
                pool_timeout=DB_POOL_TIMEOUT,
                pool_recycle=DB_POOL_RECYCLE,
                pool_pre_ping=True,
                future=True,
            )
        else:
            eng = create_engine(
                url,
                connect_args={"check_same_thread": False},
                pool_pre_ping=True,
                future=True,
            )
            @event.listens_for(eng, "connect")
            def _sqlite_pragma(dbapi_conn, _rec):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys = ON")
                cur.close()
        _ENGINES[url] = eng
        return eng


def dispose_all_engines() -> None:
    """Cleanly close all pooled database connections on application shutdown."""
    with _ENGINES_LOCK:
        for eng in _ENGINES.values():
            try:
                eng.dispose()
            except Exception:
                pass
        _ENGINES.clear()


def ensure_schema(target: str | Path | None = None) -> None:
    """Create all application tables idempotently via SQLAlchemy METADATA and backfill new columns safely.

    On PostgreSQL managed by Alembic (e.g. running under non-owner `atlas_runtime` or `atlas_worker`),
    DDL is owned exclusively by `atlas_migrator`; skip table/column DDL when Alembic has already
    initialized the schema and simply verify connectivity.
    """
    url = resolve_database_url(target)
    eng = get_engine(target)
    try:
        if eng.dialect.name == "postgresql":
            with eng.connect() as conn:
                conn.execute(text("SELECT 1"))
                role = conn.execute(text("SELECT current_user")).scalar()
                has_alembic = conn.execute(
                    text("SELECT to_regclass('public.alembic_version') IS NOT NULL")
                ).scalar()
            if has_alembic or role in ("atlas_runtime", "atlas_worker"):
                return
        METADATA.create_all(eng, checkfirst=True)
        _ensure_backward_compatible_columns(eng)
    except SAOperationalError as exc:
        raise _format_startup_error(url, exc) from None


def _ensure_backward_compatible_columns(eng: Engine) -> None:
    """Non-destructively add newly introduced nullable/defaulted columns on existing databases."""
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(eng)
    existing_tables = set(inspector.get_table_names())
    additions: dict[str, list[tuple[str, str]]] = {
        "users": [
            ("org_id", "TEXT"),
            ("department_id", "TEXT"),
            ("tier_id", "TEXT"),
            ("is_platform_admin", "INTEGER NOT NULL DEFAULT 0"),
            ("is_org_admin", "INTEGER NOT NULL DEFAULT 0"),
            ("access_revoked_at", "TEXT"),
        ],
        "database_connections": [
            ("org_id", "TEXT"),
            ("registry_id", "TEXT"),
            ("canonical_db_id", "TEXT"),
        ],
        "datasource_documents": [
            ("org_id", "TEXT"),
            ("canonical_db_id", "TEXT"),
            ("knowledge_scope", "TEXT NOT NULL DEFAULT 'private'"),
            ("approved_by_user_id", "INTEGER"),
            ("approved_at", "TEXT"),
        ],
        "query_history": [
            ("user_id", "INTEGER"),
            ("org_id", "TEXT"),
        ],
    }
    with eng.begin() as conn:
        for tbl, cols in additions.items():
            if tbl not in existing_tables:
                continue
            present = {c["name"] for c in inspector.get_columns(tbl)}
            for col_name, col_ddl in cols:
                if col_name not in present:
                    conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {col_name} {col_ddl}"))


def check_database_connectivity(target: str | Path | None = None) -> dict[str, Any]:
    """Verify live database connectivity and return safe diagnostics (never leaks credentials)."""
    eng = get_engine(target)
    dialect = eng.dialect.name
    with eng.connect() as conn:
        conn.execute(text("SELECT 1"))
        info: dict[str, Any] = {"ok": True, "dialect": dialect}
        if dialect == "postgresql":
            row = conn.execute(
                text("SELECT current_user, current_database(), pg_encoding_to_char(encoding) FROM pg_database WHERE datname = current_database()")
            ).first()
            if row:
                info.update({"user": row[0], "database": row[1], "encoding": row[2]})
        return info


# ----------------------------------------------------------------------
# Lightweight DB-API Compatibility Wrapper over SQLAlchemy Pooled Engine
# ----------------------------------------------------------------------

class _CompatRow:
    """Supports both row['col'] dict-style and row[0] positional access like sqlite3.Row."""

    __slots__ = ("_mapping", "_values")

    def __init__(self, row):
        self._mapping = row._mapping
        self._values = tuple(row)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return self._mapping[key]

    def keys(self):
        return list(self._mapping.keys())

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __contains__(self, key):
        return key in self._mapping


def _translate_qmarks(sql: str, params) -> tuple[str, dict[str, Any]]:
    """Convert positional `?` placeholders (outside quotes) to `:p0, :p1, ...`."""
    if not params:
        return sql, {}
    if isinstance(params, dict):
        return sql, params
    out: list[str] = []
    bind: dict[str, Any] = {}
    in_single = False
    in_double = False
    idx = 0
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
        elif ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
        elif ch == "?" and not in_single and not in_double:
            pname = f"p{idx}"
            bind[pname] = params[idx]
            out.append(f":{pname}")
            idx += 1
        else:
            out.append(ch)
        i += 1
    return "".join(out), bind


_INSERT_RE = re.compile(r"^\s*INSERT\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\b", re.I)
_INSERT_OR_REPLACE_RE = re.compile(
    r"^\s*INSERT\s+OR\s+REPLACE\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]+)\)\s*VALUES\s*\((.+)\)\s*$",
    re.I | re.S,
)

# Primary key columns for tables that historically used SQLite `INSERT OR REPLACE`
_UPSERT_PK_MAP: dict[str, list[str]] = {
    "dashboard_filter_cache": ["cache_key"],
    "dashboard_profile_cache": ["cache_key"],
    "dashboard_user_preferences": ["dashboard_id", "user_id"],
    "schema_workspace_layouts": ["tenant_id", "user_id", "scope_key"],
    "org_shared_knowledge": ["org_id", "canonical_db_id"],
    "schema_build_leases": ["lease_key"],
}


def _adapt_sql_for_postgres(sql: str) -> tuple[str, bool]:
    """Adapt minor SQLite idioms (INSERT OR REPLACE, INSERT OR IGNORE, RETURNING id) for PostgreSQL."""
    # 0. Translate SQLite `INSERT OR IGNORE INTO ...` -> PostgreSQL `INSERT INTO ... ON CONFLICT DO NOTHING`
    if re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", sql, re.I):
        sql = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, count=1, flags=re.I)
        if "on conflict" not in sql.lower():
            sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        return sql, False

    # 1. Translate SQLite `INSERT OR REPLACE INTO tbl (cols) VALUES (vals)` -> PostgreSQL ON CONFLICT DO UPDATE
    m_rep = _INSERT_OR_REPLACE_RE.match(sql.strip().rstrip(";"))
    if m_rep:
        tbl = m_rep.group(1)
        cols = [c.strip() for c in m_rep.group(2).split(",")]
        vals = m_rep.group(3).strip()
        pks = _UPSERT_PK_MAP.get(tbl.lower())
        if pks:
            update_cols = [c for c in cols if c.lower() not in {p.lower() for p in pks}]
            if update_cols:
                updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in update_cols)
                sql = f"INSERT INTO {tbl} ({', '.join(cols)}) VALUES ({vals}) ON CONFLICT ({', '.join(pks)}) DO UPDATE SET {updates}"
            else:
                sql = f"INSERT INTO {tbl} ({', '.join(cols)}) VALUES ({vals}) ON CONFLICT ({', '.join(pks)}) DO NOTHING"

    # 2. Append RETURNING id for serial-id INSERTs so cursor.lastrowid works on PostgreSQL
    has_returning = False
    m_ins = _INSERT_RE.match(sql)
    if m_ins and m_ins.group(1).lower() in _SERIAL_ID_TABLES and "returning" not in sql.lower():
        sql = sql.rstrip().rstrip(";") + " RETURNING id"
        has_returning = True
    return sql, has_returning


class PooledCursor:
    def __init__(self, conn: PooledConnection):
        self._conn = conn
        self._rows: list[_CompatRow] = []
        self._pos = 0
        self.lastrowid: int | None = None
        self.rowcount: int = -1

    def execute(self, sql: str, params=()) -> PooledCursor:
        dialect = self._conn._sa_conn.dialect.name
        returning_id = False
        adapted_sql = sql
        if dialect == "postgresql":
            adapted_sql, returning_id = _adapt_sql_for_postgres(sql)
        sa_sql, bind = _translate_qmarks(adapted_sql, params)
        try:
            result = self._conn._sa_conn.execute(text(sa_sql), bind)
        except (SAIntegrityError, sqlite3.IntegrityError) as exc:
            raise DBIntegrityError(str(exc)) from exc

        self.rowcount = result.rowcount if result.rowcount is not None else -1
        if returning_id and result.returns_rows:
            row = result.first()
            self.lastrowid = int(row[0]) if row is not None else None
            self._rows = []
            self._pos = 0
        elif result.returns_rows:
            self._rows = [_CompatRow(r) for r in result.fetchall()]
            self._pos = 0
            self.lastrowid = None
        else:
            self._rows = []
            self._pos = 0
            if dialect == "sqlite":
                self.lastrowid = getattr(result, "lastrowid", None)
        return self

    def fetchone(self):
        if self._pos < len(self._rows):
            r = self._rows[self._pos]
            self._pos += 1
            return r
        return None

    def fetchall(self):
        rest = self._rows[self._pos:]
        self._pos = len(self._rows)
        return rest

    def __iter__(self):
        return iter(self.fetchall())


class PooledConnection:
    """Context-managed pooled connection compatible with existing store `with self._connect() as conn:`."""

    def __init__(self, engine: Engine, *, rls_context: RLSContext | None = None):
        self._engine = engine
        self._explicit_rls = rls_context
        self._sa_conn = engine.connect()
        self._tx = self._sa_conn.begin()
        self._closed = False
        _apply_rls_context_to_tx(self._sa_conn, self._explicit_rls)

    @property
    def dialect_name(self) -> str:
        return self._sa_conn.dialect.name

    def cursor(self) -> PooledCursor:
        return PooledCursor(self)

    def execute(self, sql: str, params=()) -> PooledCursor:
        return PooledCursor(self).execute(sql, params)

    def commit(self) -> None:
        if self._tx is not None and self._tx.is_active:
            self._tx.commit()
            self._tx = self._sa_conn.begin()
            _apply_rls_context_to_tx(self._sa_conn, self._explicit_rls)

    def rollback(self) -> None:
        if self._tx is not None and self._tx.is_active:
            self._tx.rollback()
            self._tx = self._sa_conn.begin()
            _apply_rls_context_to_tx(self._sa_conn, self._explicit_rls)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._tx is not None and self._tx.is_active:
                self._tx.rollback()
        finally:
            self._sa_conn.close()

    def __enter__(self) -> PooledConnection:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if exc_type is None:
                if self._tx is not None and self._tx.is_active:
                    self._tx.commit()
            else:
                if self._tx is not None and self._tx.is_active:
                    self._tx.rollback()
        finally:
            self._closed = True
            self._sa_conn.close()


def connect(target: str | Path | None = None, *, rls_context: RLSContext | None = None) -> PooledConnection:
    return PooledConnection(get_engine(target), rls_context=rls_context)
