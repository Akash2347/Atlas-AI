"""Dialect-aware, read-only SQLAlchemy connection adapter.

The database schema is always inspected from the actual connected engine.
Connection-type-specific configuration belongs in a registry, never in plans.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import sqlite3
from pathlib import Path
import threading
import time
from typing import Any, Iterable
from urllib.parse import quote
import os

from sqlalchemy import create_engine, inspect, select, literal, text, MetaData, Table, func, bindparam
from sqlalchemy.engine import URL
from metadata.schema_inspector import make_json_safe
##############
import logging
logger = logging.getLogger(__name__)
##############


class PoolExhaustedError(TimeoutError):
    """Raised when a datasource connection pool reaches capacity or acquisition times out."""


@dataclass(frozen=True)
class DatasourcePoolConfig:
    pool_size: int = 5
    max_overflow: int = 10
    pool_timeout: float = 15.0
    pool_recycle: int = 1800
    max_queued: int = 32

    @classmethod
    def from_env(cls) -> "DatasourcePoolConfig":
        from config import (
            DATASOURCE_MAX_OVERFLOW,
            DATASOURCE_MAX_QUEUED_WAITERS,
            DATASOURCE_POOL_RECYCLE,
            DATASOURCE_POOL_SIZE,
            DATASOURCE_POOL_TIMEOUT,
        )
        return cls(
            pool_size=DATASOURCE_POOL_SIZE,
            max_overflow=DATASOURCE_MAX_OVERFLOW,
            pool_timeout=DATASOURCE_POOL_TIMEOUT,
            pool_recycle=DATASOURCE_POOL_RECYCLE,
            max_queued=DATASOURCE_MAX_QUEUED_WAITERS,
        )

    @property
    def max_concurrent(self) -> int:
        return max(1, self.pool_size + self.max_overflow)


class _BoundedPoolGate:
    """Per-datasource bounded acquisition gate with cancellable queue wait and telemetry."""

    def __init__(self, config: DatasourcePoolConfig, *, label: str = "datasource") -> None:
        self.config = config
        self.label = label
        self._cond = threading.Condition()
        self._active = 0
        self._queued = 0
        self._timeouts = 0
        self._rejections = 0

    def stats(self) -> dict[str, Any]:
        with self._cond:
            return {
                "active": self._active,
                "queued": self._queued,
                "max_concurrent": self.config.max_concurrent,
                "max_queued": self.config.max_queued,
                "pool_size": self.config.pool_size,
                "max_overflow": self.config.max_overflow,
                "pool_timeout": self.config.pool_timeout,
                "pool_recycle": self.config.pool_recycle,
                "timeouts": self._timeouts,
                "rejections": self._rejections,
            }

    @contextmanager
    def checkout(self):
        from agent.cancellation import check_cancelled
        check_cancelled()
        wait_started = time.perf_counter()
        deadline = time.monotonic() + self.config.pool_timeout
        acquired = False
        queued_here = False
        with self._cond:
            if self._active < self.config.max_concurrent:
                self._active += 1
                acquired = True
            else:
                if self._queued >= self.config.max_queued:
                    self._rejections += 1
                    raise PoolExhaustedError(
                        "Datasource connection pool queue is full; please try again shortly."
                    )
                self._queued += 1
                queued_here = True
                try:
                    while self._active >= self.config.max_concurrent:
                        check_cancelled()
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            self._timeouts += 1
                            raise PoolExhaustedError(
                                "Timed out waiting for a datasource connection; please try again."
                            )
                        self._cond.wait(timeout=min(0.05, remaining))
                    self._active += 1
                    acquired = True
                finally:
                    if queued_here:
                        self._queued -= 1
        wait_elapsed = time.perf_counter() - wait_started
        try:
            from agent.runtime.execution_budget import active_budget
            budget = active_budget.get()
            if budget is not None:
                budget.sub_stages["database_connection_wait"] = (
                    budget.sub_stages.get("database_connection_wait", 0.0) + wait_elapsed
                )
        except Exception:
            pass
        try:
            yield
        finally:
            if acquired:
                with self._cond:
                    self._active -= 1
                    self._cond.notify()

# Drivers are optional: each one is imported by SQLAlchemy only when selected.
# Frontend choices, URL dialects, and driver installation information are
# centrally declared here, rather than duplicated across app layers.
DATABASE_TYPES = {
    "mysql": {"driver": "mysql+mysqlconnector", "port": 3306, "host": True,
              "credentials": True, "driver_package": "mysql-connector-python"},
    "mariadb": {"driver": "mariadb+mariadbconnector", "port": 3306, "host": True,
                "credentials": True, "driver_package": "mariadb"},
    "postgresql": {"driver": "postgresql+psycopg", "port": 5432, "host": True,
                   "credentials": True, "driver_package": "psycopg[binary]"},
    "sqlite": {"driver": "sqlite", "port": None, "host": False,
               "credentials": False, "driver_package": "Python built-in sqlite3"},
    "mssql": {"driver": "mssql+pyodbc", "port": 1433, "host": True,
              "credentials": True, "driver_package": "pyodbc + SQL Server ODBC driver"},
    "oracle": {"driver": "oracle+oracledb", "port": 1521, "host": True,
               "credentials": True, "driver_package": "oracledb"},
    "duckdb": {"driver": "duckdb", "port": None, "host": False,
               "credentials": False, "driver_package": "duckdb + duckdb-engine"},
}


def database_type_options() -> list[dict]:
    from config import ACTIVE_SQL_SOURCE_TYPES
    return [dict(id=name, label="Microsoft SQL Server" if name == "mssql" else name.title(),
                 default_port=data["port"], requires_host=data["host"],
                 requires_credentials=data["credentials"], driver_package=data["driver_package"])
            for name, data in DATABASE_TYPES.items() if name in ACTIVE_SQL_SOURCE_TYPES]


def _local_engine(driver: str, database: str):
    path = Path(database).expanduser().resolve()
    configured_roots = os.getenv(
        "ATLAS_LOCAL_DATABASE_ROOTS",
        os.getenv("ATLAS_LOCAL_DATABASE_ROOT", "data/local_databases"),
    )
    allowed_roots = [Path(item.strip()).expanduser().resolve()
                     for item in configured_roots.split(os.pathsep) if item.strip()]
    if not any(path.is_relative_to(root) for root in allowed_roots):
        raise ValueError(
            "Local database file is outside ATLAS_LOCAL_DATABASE_ROOT(S). "
            "Add the source directory to ATLAS_LOCAL_DATABASE_ROOTS or move the file "
            "under an approved root."
        )
    if not path.is_file():
        raise ValueError("The specified local database file does not exist.")
    if driver == "sqlite":
        # SQLite is opened by its DB-API in immutable read-only mode; the web
        # application must never create or alter a user-supplied database file.
        # Use NullPool so concurrent threads never share a single raw sqlite3
        # connection handle (SQLAlchemy's default StaticPool for "sqlite://"
        # causes access violations under concurrent multi-threaded access).
        from sqlalchemy.pool import NullPool
        uri = f"file:{quote(path.as_posix(), safe='/:')}?mode=ro"
        return create_engine(
            "sqlite://",
            creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False),
            poolclass=NullPool,
        )
    # DuckDB has its own read_only option exposed by the SQLAlchemy dialect.
    return create_engine(URL.create(drivername=driver, database=str(path)),
                         connect_args={"read_only": True}, pool_pre_ping=True)


class SQLAlchemyConnector:
    def __init__(self, host: str, port: int | None, username: str, password: str,
                 database: str, connection_id: str | None = None,
                 label: str | None = None, dialect: str = "mysql",
                 pool_config: DatasourcePoolConfig | None = None):
        dialect = str(dialect).lower()
        if dialect not in DATABASE_TYPES:
            raise ValueError(f"Unsupported database type: {dialect}")
        self.dialect = dialect
        self.parameter_style = "named"
        self.host = host or ""
        self.port = int(port or 0)
        self.username = username or ""
        self.password = password or ""
        self.database_name = database
        self.connection_id = connection_id or database
        self.label = label or database
        self.pool_config = pool_config or DatasourcePoolConfig.from_env()
        self._pool_gate = _BoundedPoolGate(self.pool_config, label=self.connection_id)
        self._config_generation = 1
        kind = DATABASE_TYPES[dialect]
        windows_auth = dialect == "mssql" and not self.username and not self.password
        if kind["host"] and not (
            self.host and self.database_name
            and (self.username or windows_auth)
        ):
            raise ValueError("A host, username and database name are required.")
        if not self.database_name:
            raise ValueError("Database name/path is required.")
        driver = kind["driver"]
        if not kind["host"]:
            self.engine = _local_engine(driver, self.database_name)
        else:
            # Backend-specific URL options live only in connection configuration,
            # never in planner or query-validator branches.
            url_options = {
                "mssql": {
                    "driver": os.getenv(
                        "ATLAS_SQLSERVER_ODBC_DRIVER",
                        "ODBC Driver 18 for SQL Server"
                    ),
                    "Encrypt": "yes",
                    "TrustServerCertificate": "yes",
                },
            }.get(dialect, {})
            if windows_auth:
                url_options["Trusted_Connection"] = "yes"
            service_database = None if dialect == "oracle" else self.database_name
            if dialect == "oracle":
                url_options["service_name"] = self.database_name
            automatic_instance_port = dialect == "mssql" and ("\\" in self.host or self.host.casefold().startswith(("lpc:", "np:")))
            self.engine = create_engine(
                URL.create(
                    drivername=driver, username=self.username, password=self.password,
                    host=self.host, port=self.port or (None if automatic_instance_port else kind["port"]),
                    database=service_database, query=url_options,
                ),
                pool_size=self.pool_config.pool_size,
                max_overflow=self.pool_config.max_overflow,
                pool_timeout=self.pool_config.pool_timeout,
                pool_recycle=self.pool_config.pool_recycle,
                pool_pre_ping=True,
                hide_parameters=True,
                connect_args=self._connection_safeguards(dialect),
            )

    def pool_stats(self) -> dict[str, Any]:
        """Return safe, non-sensitive connection pool statistics."""
        return self._pool_gate.stats()

    @staticmethod
    def _connection_safeguards(dialect):
        from config import ATLAS_DB_CONNECT_TIMEOUT_SECONDS, ATLAS_DB_OPERATION_TIMEOUT_SECONDS
        return {"mysql": {"connection_timeout": ATLAS_DB_CONNECT_TIMEOUT_SECONDS,
                          "read_timeout": int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS),
                          "write_timeout": int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS)},
                "postgresql": {"connect_timeout": ATLAS_DB_CONNECT_TIMEOUT_SECONDS},
                "mssql": {"timeout": ATLAS_DB_CONNECT_TIMEOUT_SECONDS}}.get(dialect, {})

    def close(self):
        from metadata.schema_metadata_cache import invalidate_schema_metadata
        invalidate_schema_metadata(self)
        self.engine.dispose()

    def get_schema_fingerprint(self) -> str | None:
        """Return a deterministic live schema fingerprint covering tables, columns,
        types, nullability, primary keys, unique constraints, and foreign keys.

        Returns None if the dialect is unsupported or probing fails, forcing
        SchemaMetadataCache to fall back safely to fresh full reflection.
        """
        from metadata.schema_metadata_cache import hash_fingerprint_rows
        try:
            if self.dialect == "sqlite":
                stat = os.stat(self.database_name)
                with self.engine.connect() as conn:
                    schema_ver = conn.exec_driver_sql("PRAGMA schema_version").scalar()
                    master_rows = conn.exec_driver_sql(
                        "SELECT type, name, tbl_name, COALESCE(sql, '') "
                        "FROM sqlite_master "
                        "WHERE type IN ('table', 'view', 'index') "
                        "ORDER BY type, name"
                    ).fetchall()
                rows = [("meta", schema_ver, stat.st_mtime_ns, stat.st_size)] + [tuple(r) for r in master_rows]
                return hash_fingerprint_rows("sqlite", rows)

            if self.dialect == "postgresql":
                with self.engine.connect() as conn:
                    col_rows = conn.exec_driver_sql(
                        "SELECT table_schema, table_name, column_name, data_type, udt_name, "
                        "       COALESCE(CAST(character_maximum_length AS TEXT), ''), "
                        "       COALESCE(CAST(numeric_precision AS TEXT), ''), "
                        "       COALESCE(CAST(numeric_scale AS TEXT), ''), "
                        "       is_nullable, ordinal_position "
                        "FROM information_schema.columns "
                        "WHERE table_schema NOT IN ('pg_catalog', 'information_schema') "
                        "ORDER BY table_schema, table_name, ordinal_position"
                    ).fetchall()
                    con_rows = conn.exec_driver_sql(
                        "SELECT n.nspname, c.relname, con.conname, con.contype, "
                        "       pg_get_constraintdef(con.oid) "
                        "FROM pg_constraint con "
                        "JOIN pg_class c ON c.oid = con.conrelid "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') "
                        "ORDER BY n.nspname, c.relname, con.conname"
                    ).fetchall()
                rows = [("col", *r) for r in col_rows] + [("con", *r) for r in con_rows]
                return hash_fingerprint_rows("postgresql", rows)

            if self.dialect == "mysql":
                with self.engine.connect() as conn:
                    col_rows = conn.exec_driver_sql(
                        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, "
                        "       COLUMN_KEY, COALESCE(EXTRA, ''), ORDINAL_POSITION "
                        "FROM information_schema.columns "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "ORDER BY TABLE_NAME, ORDINAL_POSITION"
                    ).fetchall()
                    key_rows = conn.exec_driver_sql(
                        "SELECT TABLE_NAME, CONSTRAINT_NAME, COLUMN_NAME, ORDINAL_POSITION, "
                        "       COALESCE(REFERENCED_TABLE_NAME, ''), COALESCE(REFERENCED_COLUMN_NAME, '') "
                        "FROM information_schema.key_column_usage "
                        "WHERE TABLE_SCHEMA = DATABASE() "
                        "ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION"
                    ).fetchall()
                rows = [("col", *r) for r in col_rows] + [("key", *r) for r in key_rows]
                return hash_fingerprint_rows("mysql", rows)

            if self.dialect == "mssql":
                with self.engine.connect() as conn:
                    col_rows = conn.exec_driver_sql(
                        "SELECT OBJECT_SCHEMA_NAME(c.object_id), OBJECT_NAME(c.object_id), "
                        "       c.name, t.name, c.max_length, c.precision, c.scale, "
                        "       c.is_nullable, c.column_id "
                        "FROM sys.columns c "
                        "JOIN sys.objects o ON o.object_id = c.object_id "
                        "JOIN sys.types t ON t.user_type_id = c.user_type_id "
                        "WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 "
                        "ORDER BY OBJECT_SCHEMA_NAME(c.object_id), OBJECT_NAME(c.object_id), c.column_id"
                    ).fetchall()
                    con_rows = conn.exec_driver_sql(
                        "SELECT OBJECT_SCHEMA_NAME(ic.object_id), OBJECT_NAME(ic.object_id), "
                        "       i.name, i.is_primary_key, i.is_unique, i.is_unique_constraint, "
                        "       COALESCE(i.filter_definition, ''), COL_NAME(ic.object_id, ic.column_id), ic.key_ordinal "
                        "FROM sys.indexes i "
                        "JOIN sys.index_columns ic ON i.object_id = ic.object_id AND i.index_id = ic.index_id "
                        "JOIN sys.objects o ON o.object_id = i.object_id "
                        "WHERE o.type = 'U' AND o.is_ms_shipped = 0 AND (i.is_primary_key = 1 OR i.is_unique = 1) "
                        "ORDER BY OBJECT_SCHEMA_NAME(ic.object_id), OBJECT_NAME(ic.object_id), i.name, ic.key_ordinal"
                    ).fetchall()
                    fk_rows = conn.exec_driver_sql(
                        "SELECT fk.name, OBJECT_NAME(fkc.parent_object_id), COL_NAME(fkc.parent_object_id, fkc.parent_column_id), "
                        "       OBJECT_NAME(fkc.referenced_object_id), COL_NAME(fkc.referenced_object_id, fkc.referenced_column_id) "
                        "FROM sys.foreign_keys fk "
                        "JOIN sys.foreign_key_columns fkc ON fk.object_id = fkc.constraint_object_id "
                        "ORDER BY fk.name, fkc.constraint_column_id"
                    ).fetchall()
                rows = [("col", *r) for r in col_rows] + [("idx", *r) for r in con_rows] + [("fk", *r) for r in fk_rows]
                return hash_fingerprint_rows("mssql", rows)
        except Exception as exc:
            logger.warning("schema_fingerprint_unavailable dialect=%s error_type=%s", self.dialect, type(exc).__name__)
        return None

    def test_connection(self):
        with self.engine.connect() as connection:
            connection.execute(select(literal(1))).scalar_one()
        return True

    def _database_objects(self, inspector):
        """Find accessible physical objects via each engine's inspector API.

        SQL Server/PostgreSQL/Oracle have schema namespaces; MySQL treats a
        schema as another database, so only the selected database is inspected.
        Non-default objects retain their schema name for unambiguous queries.
        """
        default = inspector.default_schema_name
        namespaces = [default]
        if self.dialect in {"mssql", "postgresql", "oracle"}:
            try:
                namespaces.extend(inspector.get_schema_names())
            except Exception:
                # The default namespace can still be inspected without catalog-wide grants.
                pass
        system_namespaces = {
            "mssql": {"sys", "information_schema", "guest"},
            "postgresql": {"pg_catalog", "information_schema"},
            "oracle": {"sys", "system"},
        }.get(self.dialect, set())
        entries = {}
        warnings = []
        for namespace in dict.fromkeys(namespaces):
            if namespace != default and (
                str(namespace).casefold() in system_namespaces
                or (self.dialect == "postgresql" and str(namespace).casefold().startswith(("pg_toast", "pg_temp")))
            ):
                continue
            # Other schemas are optional; the default schema must be readable.
            try:
                names = [(name, False) for name in inspector.get_table_names(schema=namespace)]
                names += [(name, True) for name in inspector.get_view_names(schema=namespace)]
            except Exception:
                if namespace == default:
                    raise
                warnings.append(f"Could not inspect an additional schema ({namespace}).")
                continue
            for name, is_view in names:
                # No dataset-specific assumptions: identity comes from actual catalog.
                identifier = name if namespace == default else f"{namespace}.{name}"
                entries[identifier] = (namespace, name, is_view)
        return entries, warnings

    def get_tables(self) -> list[str]:
        objects, _ = self._database_objects(inspect(self.engine))
        return list(objects)

    def get_columns(self, table: str) -> list[dict]:
        inspector = inspect(self.engine)
        objects, _ = self._database_objects(inspector)
        if table not in objects:
            raise ValueError("Table does not exist in the selected database.")
        namespace, name, is_view = objects[table]
        keys = set() if is_view else set(
            inspector.get_pk_constraint(name, schema=namespace).get("constrained_columns") or []
        )
        return [dict(name=col["name"], type=str(col["type"]),
                     nullable=col.get("nullable", True),
                     default=None, key="PRI" if col["name"] in keys else "")
                for col in inspector.get_columns(name, schema=namespace)]

    def _get_mssql_unique_constraints(self, table_name: str, schema_name: str):
        """Discover SQL Server unique keys without dataset-specific assumptions."""

        query = text("""
            SELECT
                i.name AS constraint_name,
                i.is_unique_constraint,
                i.is_primary_key,
                i.has_filter,
                c.name AS column_name,
                ic.key_ordinal
            FROM sys.indexes AS i
            JOIN sys.tables AS t
                ON t.object_id = i.object_id
            JOIN sys.schemas AS s
                ON s.schema_id = t.schema_id
            JOIN sys.index_columns AS ic
                ON ic.object_id = i.object_id
                AND ic.index_id = i.index_id
            JOIN sys.columns AS c
                ON c.object_id = ic.object_id
                AND c.column_id = ic.column_id
            WHERE
                s.name = :schema_name
                AND t.name = :table_name
                AND i.is_unique = 1
                AND i.is_hypothetical = 0
                AND ic.key_ordinal > 0
            ORDER BY
                i.index_id,
                ic.key_ordinal
        """)

        with self.engine.connect() as connection:
            rows = connection.execute(
                query,
                {
                    "schema_name": schema_name,
                    "table_name": table_name,
                },
            ).mappings().all()

        constraints = {}

        for row in rows:
            constraint_name = row["constraint_name"]

            if constraint_name not in constraints:
                constraints[constraint_name] = {
                    "name": constraint_name,
                    "column_names": [],
                    "is_primary_key": bool(row["is_primary_key"]),
                    "is_unique_constraint": bool(row["is_unique_constraint"]),
                    "is_filtered": bool(row["has_filter"]),
                }

            constraints[constraint_name]["column_names"].append(
                row["column_name"]
            )

        return list(constraints.values())

    @staticmethod
    def _format_mssql_column_type(type_name: str, max_length: int | None, precision: int | None, scale: int | None) -> str:
        t = str(type_name or "").lower()
        if t == "int":
            return "INTEGER"
        if t in {"nvarchar", "nchar"}:
            if max_length is None or max_length < 0:
                return f"{t.upper()}(max)"
            return f"{t.upper()}({max_length // 2})"
        if t in {"varchar", "char", "varbinary", "binary"}:
            if max_length is None or max_length < 0:
                return f"{t.upper()}(max)"
            return f"{t.upper()}({max_length})"
        if t in {"decimal", "numeric"}:
            return f"{t.upper()}({precision}, {scale})"
        if t in {"datetime2", "datetimeoffset", "time"} and scale is not None:
            return f"{t.upper()}({scale})"
        return t.upper()

    @staticmethod
    def _format_pg_column_type(formatted_type: str) -> str:
        raw = str(formatted_type or "").strip()
        low = raw.lower()
        if low.startswith("character varying"):
            return "VARCHAR" + raw[len("character varying"):]
        if low.startswith("character("):
            return "CHAR" + raw[len("character"):]
        if low == "timestamp without time zone":
            return "TIMESTAMP"
        if low == "timestamp with time zone":
            return "TIMESTAMP WITH TIME ZONE"
        return raw.upper()

    def _get_schema_metadata_mssql_batched(self) -> dict:
        """Batched catalog introspection for Microsoft SQL Server (4 queries, 1 connection)."""
        system_schemas = {"sys", "information_schema", "guest"}
        warnings: list[str] = []
        with self.engine.connect() as conn:
            default = conn.execute(text("SELECT SCHEMA_NAME()")).scalar() or "dbo"

            obj_rows = conn.execute(
                text("""
                    SELECT
                        s.name AS schema_name,
                        o.name AS object_name,
                        o.type AS object_type,
                        CAST(ep.value AS NVARCHAR(MAX)) AS table_comment
                    FROM sys.objects AS o
                    JOIN sys.schemas AS s
                        ON s.schema_id = o.schema_id
                    LEFT JOIN sys.extended_properties AS ep
                        ON ep.major_id = o.object_id
                        AND ep.minor_id = 0
                        AND ep.class = 1
                        AND ep.name = 'MS_Description'
                    WHERE o.type IN ('U', 'V')
                        AND o.is_ms_shipped = 0
                        AND (s.name = :default_schema OR LOWER(s.name) NOT IN ('sys', 'information_schema', 'guest'))
                    ORDER BY s.name, o.name
                """),
                {"default_schema": default},
            ).mappings().all()

            objects: dict[str, tuple[str, str, bool]] = {}
            table_comments: dict[str, str] = {}
            for r in obj_rows:
                ns = str(r["schema_name"])
                name = str(r["object_name"])
                if ns != default and ns.casefold() in system_schemas:
                    continue
                is_view = str(r["object_type"]).strip() == "V"
                identifier = name if ns == default else f"{ns}.{name}"
                objects[identifier] = (ns, name, is_view)
                if r["table_comment"]:
                    table_comments[identifier] = str(r["table_comment"])

            catalog_ids = {
                (ns.casefold(), name.casefold()): key
                for key, (ns, name, _) in objects.items()
            }

            col_rows = conn.execute(
                text("""
                    SELECT
                        s.name AS schema_name,
                        o.name AS object_name,
                        c.name AS column_name,
                        t.name AS type_name,
                        c.max_length,
                        c.precision,
                        c.scale,
                        c.is_nullable,
                        CAST(ep.value AS NVARCHAR(MAX)) AS column_comment,
                        cc.definition AS computed_definition,
                        cc.is_persisted AS computed_persisted
                    FROM sys.columns AS c
                    JOIN sys.objects AS o
                        ON o.object_id = c.object_id
                    JOIN sys.schemas AS s
                        ON s.schema_id = o.schema_id
                    JOIN sys.types AS t
                        ON t.user_type_id = c.user_type_id
                    LEFT JOIN sys.extended_properties AS ep
                        ON ep.major_id = c.object_id
                        AND ep.minor_id = c.column_id
                        AND ep.class = 1
                        AND ep.name = 'MS_Description'
                    LEFT JOIN sys.computed_columns AS cc
                        ON cc.object_id = c.object_id
                        AND cc.column_id = c.column_id
                    WHERE o.type IN ('U', 'V')
                        AND o.is_ms_shipped = 0
                        AND (s.name = :default_schema OR LOWER(s.name) NOT IN ('sys', 'information_schema', 'guest'))
                    ORDER BY s.name, o.name, c.column_id
                """),
                {"default_schema": default},
            ).mappings().all()

            idx_rows = conn.execute(
                text("""
                    SELECT
                        s.name AS schema_name,
                        t.name AS table_name,
                        i.name AS constraint_name,
                        i.index_id,
                        i.is_unique_constraint,
                        i.is_primary_key,
                        i.has_filter,
                        c.name AS column_name,
                        ic.key_ordinal
                    FROM sys.indexes AS i
                    JOIN sys.tables AS t
                        ON t.object_id = i.object_id
                    JOIN sys.schemas AS s
                        ON s.schema_id = t.schema_id
                    JOIN sys.index_columns AS ic
                        ON ic.object_id = i.object_id
                        AND ic.index_id = i.index_id
                    JOIN sys.columns AS c
                        ON c.object_id = ic.object_id
                        AND c.column_id = ic.column_id
                    WHERE t.is_ms_shipped = 0
                        AND (i.is_unique = 1 OR i.is_primary_key = 1)
                        AND i.is_hypothetical = 0
                        AND ic.key_ordinal > 0
                        AND (s.name = :default_schema OR LOWER(s.name) NOT IN ('sys', 'information_schema', 'guest'))
                    ORDER BY s.name, t.name, i.index_id, ic.key_ordinal
                """),
                {"default_schema": default},
            ).mappings().all()

            fk_rows = conn.execute(
                text("""
                    SELECT
                        fk.object_id AS fk_id,
                        ps.name AS parent_schema,
                        po.name AS parent_table,
                        pc.name AS parent_column,
                        rs.name AS ref_schema,
                        ro.name AS ref_table,
                        rc.name AS ref_column,
                        fkc.constraint_column_id
                    FROM sys.foreign_keys AS fk
                    JOIN sys.foreign_key_columns AS fkc
                        ON fkc.constraint_object_id = fk.object_id
                    JOIN sys.objects AS po
                        ON po.object_id = fkc.parent_object_id
                    JOIN sys.schemas AS ps
                        ON ps.schema_id = po.schema_id
                    JOIN sys.columns AS pc
                        ON pc.object_id = fkc.parent_object_id
                        AND pc.column_id = fkc.parent_column_id
                    JOIN sys.objects AS ro
                        ON ro.object_id = fkc.referenced_object_id
                    JOIN sys.schemas AS rs
                        ON rs.schema_id = ro.schema_id
                    JOIN sys.columns AS rc
                        ON rc.object_id = fkc.referenced_object_id
                        AND rc.column_id = fkc.referenced_column_id
                    WHERE po.is_ms_shipped = 0
                    ORDER BY ps.name, po.name, fk.object_id, fkc.constraint_column_id
                """),
            ).mappings().all()

        pks_by_table: dict[str, set[str]] = {}
        ucs_by_table: dict[str, dict[str, dict]] = {}
        for r in idx_rows:
            ident = catalog_ids.get((str(r["schema_name"]).casefold(), str(r["table_name"]).casefold()))
            if not ident:
                continue
            cname = str(r["constraint_name"])
            col_name = str(r["column_name"])
            if r["is_primary_key"]:
                pks_by_table.setdefault(ident, set()).add(col_name)
            t_ucs = ucs_by_table.setdefault(ident, {})
            if cname not in t_ucs:
                t_ucs[cname] = {
                    "name": cname,
                    "column_names": [],
                    "is_primary_key": bool(r["is_primary_key"]),
                    "is_unique_constraint": bool(r["is_unique_constraint"]),
                    "is_filtered": bool(r["has_filter"]),
                }
            t_ucs[cname]["column_names"].append(col_name)

        cols_by_table: dict[str, dict[str, dict]] = {}
        for r in col_rows:
            ident = catalog_ids.get((str(r["schema_name"]).casefold(), str(r["object_name"]).casefold()))
            if not ident:
                continue
            col_name = str(r["column_name"])
            col_entry: dict[str, Any] = {
                "type": self._format_mssql_column_type(r["type_name"], r["max_length"], r["precision"], r["scale"]),
                "nullable": bool(r["is_nullable"]),
                "primary_key": col_name in pks_by_table.get(ident, set()),
            }
            if r["column_comment"]:
                col_entry["description"] = str(r["column_comment"])
            if r["computed_definition"] is not None:
                col_entry["computed"] = {
                    "sqltext": str(r["computed_definition"]),
                    "persisted": bool(r["computed_persisted"]),
                }
            cols_by_table.setdefault(ident, {})[col_name] = col_entry

        tables: dict[str, dict[str, Any]] = {}
        for identifier, (ns, name, is_view) in objects.items():
            entry: dict[str, Any] = {
                "name": name,
                "schema": ns if ns != default else None,
                "columns": cols_by_table.get(identifier, {}),
            }
            if identifier in table_comments:
                entry["description"] = table_comments[identifier]
            if is_view:
                entry["unique_constraints"] = None
                entry["unique_constraints_status"] = "not_applicable"
            else:
                entry["unique_constraints"] = list(ucs_by_table.get(identifier, {}).values())
                entry["unique_constraints_status"] = "verified"
            tables[identifier] = entry

        fk_groups: dict[int, dict[str, Any]] = {}
        for r in fk_rows:
            src_ident = catalog_ids.get((str(r["parent_schema"]).casefold(), str(r["parent_table"]).casefold()))
            dst_ident = catalog_ids.get((str(r["ref_schema"]).casefold(), str(r["ref_table"]).casefold()))
            if not src_ident or not dst_ident:
                continue
            fk_id = int(r["fk_id"])
            grp = fk_groups.get(fk_id)
            if grp is None:
                grp = {
                    "from_table": src_ident,
                    "from_columns": [],
                    "to_table": dst_ident,
                    "to_columns": [],
                }
                fk_groups[fk_id] = grp
            grp["from_columns"].append(str(r["parent_column"]))
            grp["to_columns"].append(str(r["ref_column"]))

        version_parts = getattr(self.engine.dialect, "server_version_info", None)
        version = ".".join(map(str, version_parts)) if version_parts else None
        return {
            "tables": tables,
            "relationships": list(fk_groups.values()),
            "dialect": getattr(self.engine.dialect, "name", self.dialect),
            "parameter_style": getattr(self, "parameter_style", "named"),
            "server_version": version,
            "inspection_warnings": warnings,
        }

    def _get_schema_metadata_postgresql_batched(self) -> dict:
        """Batched catalog introspection for PostgreSQL (4 queries, 1 connection)."""
        warnings: list[str] = []
        with self.engine.connect() as conn:
            default = conn.execute(text("SELECT current_schema()")).scalar() or "public"

            obj_rows = conn.execute(
                text("""
                    SELECT
                        n.nspname AS schema_name,
                        c.relname AS object_name,
                        c.relkind AS relkind,
                        pg_catalog.obj_description(c.oid, 'pg_class') AS table_comment
                    FROM pg_catalog.pg_class AS c
                    JOIN pg_catalog.pg_namespace AS n
                        ON n.oid = c.relnamespace
                    WHERE c.relkind IN ('r', 'p', 'f', 'v')
                        AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
                        AND (
                            n.nspname = :default_schema
                            OR (
                                n.nspname NOT IN ('pg_catalog', 'information_schema')
                                AND n.nspname NOT LIKE 'pg_toast%'
                                AND n.nspname NOT LIKE 'pg_temp%'
                            )
                        )
                    ORDER BY n.nspname, c.relname
                """),
                {"default_schema": default},
            ).mappings().all()

            objects: dict[str, tuple[str, str, bool]] = {}
            table_comments: dict[str, str] = {}
            for r in obj_rows:
                ns = str(r["schema_name"])
                name = str(r["object_name"])
                is_view = str(r["relkind"]).strip() == "v"
                identifier = name if ns == default else f"{ns}.{name}"
                objects[identifier] = (ns, name, is_view)
                if r["table_comment"]:
                    table_comments[identifier] = str(r["table_comment"])

            catalog_ids = {
                (ns.casefold(), name.casefold()): key
                for key, (ns, name, _) in objects.items()
            }

            col_rows = conn.execute(
                text("""
                    SELECT
                        n.nspname AS schema_name,
                        c.relname AS object_name,
                        a.attname AS column_name,
                        pg_catalog.format_type(a.atttypid, a.atttypmod) AS formatted_type,
                        NOT a.attnotnull AS is_nullable,
                        pg_catalog.col_description(c.oid, a.attnum) AS column_comment,
                        a.attgenerated AS attgenerated,
                        pg_catalog.pg_get_expr(ad.adbin, ad.adrelid) AS default_expr
                    FROM pg_catalog.pg_attribute AS a
                    JOIN pg_catalog.pg_class AS c
                        ON c.oid = a.attrelid
                    JOIN pg_catalog.pg_namespace AS n
                        ON n.oid = c.relnamespace
                    LEFT JOIN pg_catalog.pg_attrdef AS ad
                        ON ad.adrelid = a.attrelid
                        AND ad.adnum = a.attnum
                    WHERE c.relkind IN ('r', 'p', 'f', 'v')
                        AND a.attnum > 0
                        AND NOT a.attisdropped
                        AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
                        AND (
                            n.nspname = :default_schema
                            OR (
                                n.nspname NOT IN ('pg_catalog', 'information_schema')
                                AND n.nspname NOT LIKE 'pg_toast%'
                                AND n.nspname NOT LIKE 'pg_temp%'
                            )
                        )
                    ORDER BY n.nspname, c.relname, a.attnum
                """),
                {"default_schema": default},
            ).mappings().all()

            con_rows = conn.execute(
                text("""
                    SELECT
                        n.nspname AS schema_name,
                        c.relname AS table_name,
                        con.oid AS con_oid,
                        con.conname AS constraint_name,
                        con.contype AS contype,
                        pg_catalog.obj_description(con.oid, 'pg_constraint') AS con_comment,
                        a.attname AS column_name,
                        k.ord AS key_ordinal
                    FROM pg_catalog.pg_constraint AS con
                    JOIN pg_catalog.pg_class AS c
                        ON c.oid = con.conrelid
                    JOIN pg_catalog.pg_namespace AS n
                        ON n.oid = c.relnamespace
                    CROSS JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_catalog.pg_attribute AS a
                        ON a.attrelid = con.conrelid
                        AND a.attnum = k.attnum
                    WHERE con.contype IN ('p', 'u')
                        AND pg_catalog.has_schema_privilege(n.oid, 'USAGE')
                        AND (
                            n.nspname = :default_schema
                            OR (
                                n.nspname NOT IN ('pg_catalog', 'information_schema')
                                AND n.nspname NOT LIKE 'pg_toast%'
                                AND n.nspname NOT LIKE 'pg_temp%'
                            )
                        )
                    ORDER BY n.nspname, c.relname, con.oid, k.ord
                """),
                {"default_schema": default},
            ).mappings().all()

            fk_rows = conn.execute(
                text("""
                    SELECT
                        con.oid AS con_oid,
                        sn.nspname AS src_schema,
                        sc.relname AS src_table,
                        sa.attname AS src_column,
                        rn.nspname AS ref_schema,
                        rc.relname AS ref_table,
                        ra.attname AS ref_column,
                        k.ord AS key_ordinal
                    FROM pg_catalog.pg_constraint AS con
                    JOIN pg_catalog.pg_class AS sc
                        ON sc.oid = con.conrelid
                    JOIN pg_catalog.pg_namespace AS sn
                        ON sn.oid = sc.relnamespace
                    JOIN pg_catalog.pg_class AS rc
                        ON rc.oid = con.confrelid
                    JOIN pg_catalog.pg_namespace AS rn
                        ON rn.oid = rc.relnamespace
                    CROSS JOIN LATERAL unnest(con.conkey, con.confkey) WITH ORDINALITY AS k(satt, ratt, ord)
                    JOIN pg_catalog.pg_attribute AS sa
                        ON sa.attrelid = con.conrelid
                        AND sa.attnum = k.satt
                    JOIN pg_catalog.pg_attribute AS ra
                        ON ra.attrelid = con.confrelid
                        AND ra.attnum = k.ratt
                    WHERE con.contype = 'f'
                        AND pg_catalog.has_schema_privilege(sn.oid, 'USAGE')
                    ORDER BY sn.nspname, sc.relname, con.oid, k.ord
                """),
            ).mappings().all()

        pks_by_table: dict[str, set[str]] = {}
        ucs_by_table: dict[str, dict[int, dict]] = {}
        for r in con_rows:
            ident = catalog_ids.get((str(r["schema_name"]).casefold(), str(r["table_name"]).casefold()))
            if not ident:
                continue
            col_name = str(r["column_name"])
            if str(r["contype"]).strip() == "p":
                pks_by_table.setdefault(ident, set()).add(col_name)
            else:
                oid = int(r["con_oid"])
                t_ucs = ucs_by_table.setdefault(ident, {})
                if oid not in t_ucs:
                    t_ucs[oid] = {
                        "name": str(r["constraint_name"]),
                        "column_names": [],
                        "comment": r["con_comment"],
                    }
                t_ucs[oid]["column_names"].append(col_name)

        cols_by_table: dict[str, dict[str, dict]] = {}
        for r in col_rows:
            ident = catalog_ids.get((str(r["schema_name"]).casefold(), str(r["object_name"]).casefold()))
            if not ident:
                continue
            col_name = str(r["column_name"])
            col_entry: dict[str, Any] = {
                "type": self._format_pg_column_type(r["formatted_type"]),
                "nullable": bool(r["is_nullable"]),
                "primary_key": col_name in pks_by_table.get(ident, set()),
            }
            if r["column_comment"]:
                col_entry["description"] = str(r["column_comment"])
            if r["attgenerated"] and str(r["attgenerated"]).strip() and r["default_expr"]:
                col_entry["computed"] = {
                    "sqltext": str(r["default_expr"]),
                    "persisted": str(r["attgenerated"]).strip() == "s",
                }
            cols_by_table.setdefault(ident, {})[col_name] = col_entry

        tables: dict[str, dict[str, Any]] = {}
        for identifier, (ns, name, is_view) in objects.items():
            entry: dict[str, Any] = {
                "name": name,
                "schema": ns if ns != default else None,
                "columns": cols_by_table.get(identifier, {}),
            }
            if identifier in table_comments:
                entry["description"] = table_comments[identifier]
            if is_view:
                entry["unique_constraints"] = None
                entry["unique_constraints_status"] = "not_applicable"
            else:
                entry["unique_constraints"] = list(ucs_by_table.get(identifier, {}).values())
                entry["unique_constraints_status"] = "verified"
            tables[identifier] = entry

        fk_groups: dict[int, dict[str, Any]] = {}
        for r in fk_rows:
            src_ident = catalog_ids.get((str(r["src_schema"]).casefold(), str(r["src_table"]).casefold()))
            dst_ident = catalog_ids.get((str(r["ref_schema"]).casefold(), str(r["ref_table"]).casefold()))
            if not src_ident or not dst_ident:
                continue
            oid = int(r["con_oid"])
            grp = fk_groups.get(oid)
            if grp is None:
                grp = {
                    "from_table": src_ident,
                    "from_columns": [],
                    "to_table": dst_ident,
                    "to_columns": [],
                }
                fk_groups[oid] = grp
            grp["from_columns"].append(str(r["src_column"]))
            grp["to_columns"].append(str(r["ref_column"]))

        version_parts = getattr(self.engine.dialect, "server_version_info", None)
        version = ".".join(map(str, version_parts)) if version_parts else None
        return {
            "tables": tables,
            "relationships": list(fk_groups.values()),
            "dialect": getattr(self.engine.dialect, "name", self.dialect),
            "parameter_style": getattr(self, "parameter_style", "named"),
            "server_version": version,
            "inspection_warnings": warnings,
        }

    def _get_schema_metadata_mysql_batched(self) -> dict:
        """Batched INFORMATION_SCHEMA introspection for MySQL / MariaDB (4 queries, 1 connection)."""
        warnings: list[str] = []
        with self.engine.connect() as conn:
            default = conn.execute(text("SELECT DATABASE()")).scalar()
            if not default:
                raise RuntimeError("No active MySQL database selected")

            obj_rows = conn.execute(
                text("""
                    SELECT TABLE_NAME, TABLE_TYPE, TABLE_COMMENT
                    FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_SCHEMA = :schema_name
                        AND TABLE_TYPE IN ('BASE TABLE', 'VIEW')
                    ORDER BY TABLE_NAME
                """),
                {"schema_name": default},
            ).mappings().all()

            objects: dict[str, tuple[str, str, bool]] = {}
            table_comments: dict[str, str] = {}
            for r in obj_rows:
                name = str(r["TABLE_NAME"])
                is_view = str(r["TABLE_TYPE"]).upper() == "VIEW"
                objects[name] = (str(default), name, is_view)
                comment = str(r["TABLE_COMMENT"] or "").strip()
                if comment and not (is_view and comment.upper() == "VIEW"):
                    table_comments[name] = comment

            catalog_ids = {name.casefold(): name for name in objects}

            col_rows = conn.execute(
                text("""
                    SELECT
                        TABLE_NAME,
                        COLUMN_NAME,
                        COLUMN_TYPE,
                        IS_NULLABLE,
                        COLUMN_COMMENT,
                        EXTRA,
                        GENERATION_EXPRESSION
                    FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_SCHEMA = :schema_name
                    ORDER BY TABLE_NAME, ORDINAL_POSITION
                """),
                {"schema_name": default},
            ).mappings().all()

            con_rows = conn.execute(
                text("""
                    SELECT
                        tc.TABLE_NAME,
                        tc.CONSTRAINT_NAME,
                        tc.CONSTRAINT_TYPE,
                        kcu.COLUMN_NAME,
                        kcu.ORDINAL_POSITION
                    FROM INFORMATION_SCHEMA.TABLE_CONSTRAINTS AS tc
                    JOIN INFORMATION_SCHEMA.KEY_COLUMN_USAGE AS kcu
                        ON tc.CONSTRAINT_SCHEMA = kcu.CONSTRAINT_SCHEMA
                        AND tc.TABLE_NAME = kcu.TABLE_NAME
                        AND tc.CONSTRAINT_NAME = kcu.CONSTRAINT_NAME
                    WHERE tc.TABLE_SCHEMA = :schema_name
                        AND tc.CONSTRAINT_TYPE IN ('PRIMARY KEY', 'UNIQUE')
                    ORDER BY tc.TABLE_NAME, tc.CONSTRAINT_NAME, kcu.ORDINAL_POSITION
                """),
                {"schema_name": default},
            ).mappings().all()

            fk_rows = conn.execute(
                text("""
                    SELECT
                        TABLE_NAME,
                        CONSTRAINT_NAME,
                        COLUMN_NAME,
                        REFERENCED_TABLE_SCHEMA,
                        REFERENCED_TABLE_NAME,
                        REFERENCED_COLUMN_NAME,
                        ORDINAL_POSITION
                    FROM INFORMATION_SCHEMA.KEY_COLUMN_USAGE
                    WHERE TABLE_SCHEMA = :schema_name
                        AND REFERENCED_TABLE_NAME IS NOT NULL
                    ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION
                """),
                {"schema_name": default},
            ).mappings().all()

        pks_by_table: dict[str, set[str]] = {}
        ucs_by_table: dict[str, dict[str, dict]] = {}
        for r in con_rows:
            ident = catalog_ids.get(str(r["TABLE_NAME"]).casefold())
            if not ident:
                continue
            col_name = str(r["COLUMN_NAME"])
            ctype = str(r["CONSTRAINT_TYPE"]).upper()
            if ctype == "PRIMARY KEY":
                pks_by_table.setdefault(ident, set()).add(col_name)
            elif ctype == "UNIQUE":
                cname = str(r["CONSTRAINT_NAME"])
                t_ucs = ucs_by_table.setdefault(ident, {})
                if cname not in t_ucs:
                    t_ucs[cname] = {"name": cname, "column_names": []}
                t_ucs[cname]["column_names"].append(col_name)

        cols_by_table: dict[str, dict[str, dict]] = {}
        for r in col_rows:
            ident = catalog_ids.get(str(r["TABLE_NAME"]).casefold())
            if not ident:
                continue
            col_name = str(r["COLUMN_NAME"])
            col_entry: dict[str, Any] = {
                "type": str(r["COLUMN_TYPE"] or "").upper(),
                "nullable": str(r["IS_NULLABLE"]).upper() == "YES",
                "primary_key": col_name in pks_by_table.get(ident, set()),
            }
            if r["COLUMN_COMMENT"]:
                col_entry["description"] = str(r["COLUMN_COMMENT"])
            gen_expr = str(r["GENERATION_EXPRESSION"] or "").strip()
            if gen_expr:
                col_entry["computed"] = {
                    "sqltext": gen_expr,
                    "persisted": "STORED" in str(r["EXTRA"] or "").upper(),
                }
            cols_by_table.setdefault(ident, {})[col_name] = col_entry

        tables: dict[str, dict[str, Any]] = {}
        for identifier, (_ns, name, is_view) in objects.items():
            entry: dict[str, Any] = {
                "name": name,
                "schema": None,
                "columns": cols_by_table.get(identifier, {}),
            }
            if identifier in table_comments:
                entry["description"] = table_comments[identifier]
            if is_view:
                entry["unique_constraints"] = None
                entry["unique_constraints_status"] = "not_applicable"
            else:
                entry["unique_constraints"] = list(ucs_by_table.get(identifier, {}).values())
                entry["unique_constraints_status"] = "verified"
            tables[identifier] = entry

        fk_groups: dict[tuple[str, str], dict[str, Any]] = {}
        default_cf = str(default).casefold()
        for r in fk_rows:
            if str(r["REFERENCED_TABLE_SCHEMA"] or "").casefold() != default_cf:
                continue
            src_ident = catalog_ids.get(str(r["TABLE_NAME"]).casefold())
            dst_ident = catalog_ids.get(str(r["REFERENCED_TABLE_NAME"]).casefold())
            if not src_ident or not dst_ident:
                continue
            fk_key = (src_ident, str(r["CONSTRAINT_NAME"]))
            grp = fk_groups.get(fk_key)
            if grp is None:
                grp = {
                    "from_table": src_ident,
                    "from_columns": [],
                    "to_table": dst_ident,
                    "to_columns": [],
                }
                fk_groups[fk_key] = grp
            grp["from_columns"].append(str(r["COLUMN_NAME"]))
            grp["to_columns"].append(str(r["REFERENCED_COLUMN_NAME"]))

        version_parts = getattr(self.engine.dialect, "server_version_info", None)
        version = ".".join(map(str, version_parts)) if version_parts else None
        return {
            "tables": tables,
            "relationships": list(fk_groups.values()),
            "dialect": getattr(self.engine.dialect, "name", self.dialect),
            "parameter_style": getattr(self, "parameter_style", "named"),
            "server_version": version,
            "inspection_warnings": warnings,
        }

    def get_schema_metadata(self) -> dict:
        if self.dialect in {"mssql", "postgresql", "mysql", "mariadb"}:
            try:
                if self.dialect == "mssql":
                    return self._get_schema_metadata_mssql_batched()
                if self.dialect == "postgresql":
                    return self._get_schema_metadata_postgresql_batched()
                return self._get_schema_metadata_mysql_batched()
            except Exception as exc:
                logger.warning(
                    "batched_schema_introspection_fallback dialect=%s error_type=%s",
                    self.dialect,
                    type(exc).__name__,
                )
        return self._get_schema_metadata_legacy()

    def _get_schema_metadata_legacy(self) -> dict:
        inspector = inspect(self.engine)
        objects, warnings = self._database_objects(inspector)
        tables = {}
        relationships = []
        default = inspector.default_schema_name
        catalog_ids = {(str(namespace).casefold(), str(name).casefold()): key
                       for key, (namespace, name, _) in objects.items()}
        for identifier, (namespace, name, is_view) in objects.items():
            try:
                columns = inspector.get_columns(name, schema=namespace)
            except Exception:
                warnings.append(f"Could not read columns for object {identifier}.")
                continue
            try:
                pks = set() if is_view else set(
                    inspector.get_pk_constraint(name, schema=namespace).get("constrained_columns") or []
                )
            except Exception:
                pks = set()
                warnings.append(f"Could not read primary-key metadata for {identifier}.")
            tables[identifier] = {
                "name": name, "schema": namespace if namespace != default else None,
                "columns": {
                    col["name"]: {"type": str(col["type"]),
                                  "nullable": bool(col.get("nullable", True)),
                                  "primary_key": col["name"] in pks,
                                  **({"description": col["comment"]} if col.get("comment") else {}),
                                  **({"computed": col["computed"]} if col.get("computed") else {})}
                    for col in columns
                },
            }
            comment_reader = getattr(inspector, "get_table_comment", None)
            if comment_reader:
                from sqlalchemy.exc import SQLAlchemyError
                try:
                    description = comment_reader(name, schema=namespace).get("text")
                    if description: tables[identifier]["description"] = description
                except (NotImplementedError, SQLAlchemyError):
                    warnings.append(f"Source descriptions unavailable for {identifier}.")
            if self.dialect == "sqlite" and pks:
                # SQLite permits NULLs in ordinary TEXT/composite PRIMARY KEYs.
                # A rowid-alias PK has no separate PK index and is non-null;
                # WITHOUT ROWID/explicit NOT NULL keys are reported non-null.
                if len(pks) == 1:
                    try:
                        quote_name = self.engine.dialect.identifier_preparer.quote
                        with self.engine.connect() as probe:
                            indexes = probe.exec_driver_sql(f"PRAGMA {quote_name(namespace)}.index_list({quote_name(name)})").mappings().all()
                        if not any(index.get("origin") == "pk" for index in indexes):
                            tables[identifier]["columns"][next(iter(pks))]["nullable"] = False
                    except Exception as exc:
                        logger.warning("Primary-key nullability inspection unavailable error_type=%s", type(exc).__name__)
                tables[identifier]["primary_key_is_unique"] = all(not tables[identifier]["columns"][key]["nullable"] for key in pks)
            tables[identifier]["unique_constraints"] = None

            if is_view:
                tables[identifier]["unique_constraints_status"] = "not_applicable"

            else:
                try:
                    if self.dialect == "mssql":
                        constraints = self._get_mssql_unique_constraints(
                            name,
                            namespace,
                        )
                    else:
                        constraints = inspector.get_unique_constraints(
                            name,
                            schema=namespace,
                        )

                    tables[identifier]["unique_constraints"] = constraints
                    tables[identifier]["unique_constraints_status"] = "verified"

                except Exception as exc:
                    tables[identifier]["unique_constraints_status"] = "unavailable"

                    logger.warning("Unique-key inspection unavailable dialect=%s error_type=%s", self.dialect, type(exc).__name__)

                    warnings.append(
                        f"Could not read unique-key metadata for {identifier}."
                    )
            #unique_reader = getattr(inspector, "get_unique_constraints", None)
            #if unique_reader and not is_view:
             #   try:
              #      tables[identifier]["unique_constraints"] = unique_reader(name, schema=namespace)
               # except Exception:
                #    warnings.append(f"Could not read unique-key metadata for {identifier}.")
            try:
                foreign_keys = [] if is_view else inspector.get_foreign_keys(name, schema=namespace)
            except Exception:
                foreign_keys = []
                warnings.append(f"Could not read foreign keys for {identifier}.")
            for fk in foreign_keys:
                if not fk.get("referred_table"):
                    continue
                target_namespace = fk.get("referred_schema") or namespace
                target = catalog_ids.get((str(target_namespace).casefold(),
                                          str(fk["referred_table"]).casefold()))
                if target is None:
                    continue  # FK target not visible: never fabricate a join.
                relationships.append({
                    "from_table": identifier,
                    "from_columns": list(fk.get("constrained_columns") or []),
                    "to_table": target,
                    "to_columns": list(fk.get("referred_columns") or []),
                })
        version_parts = getattr(self.engine.dialect, "server_version_info", None)
        version = ".".join(map(str, version_parts)) if version_parts else None
        return {"tables": tables, "relationships": relationships,
                "dialect": getattr(self.engine.dialect, "name", self.dialect),
                "parameter_style": getattr(self, "parameter_style", "named"),
                "server_version": version, "inspection_warnings": warnings}

    def _quoted_table(self, table: str) -> str:
        objects, _ = self._database_objects(inspect(self.engine))
        if table not in objects:
            raise ValueError("Unknown table")
        namespace, name, _ = objects[table]
        q = self.engine.dialect.identifier_preparer.quote
        default = inspect(self.engine).default_schema_name
        return f"{q(namespace)}.{q(name)}" if namespace != default else q(name)

    def get_row_count(self, table: str):
        with self.engine.connect() as connection:
            return int(connection.execute(text(f"SELECT COUNT(*) FROM {self._quoted_table(table)}")).scalar() or 0)

    def get_preview(self, table: str, limit: int = 5):
        sql = f"SELECT * FROM {self._quoted_table(table)}"
        rows = self.execute_select(sql, [], max_rows=max(1, min(int(limit), 10)))
        return rows["rows"]

    def execute_select(self, sql: str, params: Iterable[Any] | None = None,
                       max_rows: int | None = None):
        if max_rows is None:
            from agent.runtime.result_store import ResultStore
            result = ResultStore().materialize(self.iter_select(sql, params))
            result["sql"] = sql
            return result
        batches = self.iter_select(sql, params, batch_size=max_rows + 1)
        try:
            first = next(batches)
            records = first["rows"]
            return {"rows": records[:max_rows], "columns": first["columns"], "row_count": min(len(records), max_rows),
                    "truncated": len(records) > max_rows, "sql": sql}
        finally:
            batches.close()

    def iter_select(self, sql: str, params=None, *, batch_size=None):
        """SQLAlchemy named binds are passed as values, never string-substituted.

        SELECT-only AST checks run in SQLExecutor before reaching this method.
        Least-privilege database credentials are still required for network DBs.
        """
        from config import RESULT_BATCH_SIZE
        batch_size = batch_size or RESULT_BATCH_SIZE
        with self._pool_gate.checkout():
            # mysqlconnector's SQLAlchemy default cursor is buffered despite
            # stream_results=True. Its explicit unbuffered DBAPI adapter is required.
            streamers = {"mysqlconnector": self._iter_mysqlconnector}
            if self.engine.dialect.driver in streamers:
                yield from streamers[self.engine.dialect.driver](sql, params, batch_size)
                return
            binds = {f"p{i}": value for i, value in enumerate(params or ())}
            with self.engine.connect() as connection:
                from agent.runtime.execution_budget import active_budget
                budget = active_budget.get()
                raw = connection.connection.driver_connection
                if self.dialect == "mssql":
                    from config import ATLAS_DB_OPERATION_TIMEOUT_SECONDS
                    raw.timeout = max(1, int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS))
                guarded = self.dialect == "sqlite" and budget is not None and hasattr(raw, "set_progress_handler")
                if budget:
                    budget.check()
                if guarded:
                    def interrupted():
                        try:
                            budget.check()
                            return 0
                        except Exception:
                            return 1
                    raw.set_progress_handler(interrupted, 1000)
                try:
                    result = connection.execution_options(stream_results=True, max_row_buffer=batch_size).execute(text(sql), binds)
                    columns = list(result.keys())
                    while True:
                        from agent.cancellation import check_cancelled
                        check_cancelled()
                        if budget:
                            budget.check()
                        records = result.fetchmany(batch_size)
                        rows = [dict(zip(columns, (make_json_safe(v) for v in row))) for row in records]
                        yield {"rows": rows, "columns": columns}
                        if not records:
                            break
                except Exception:
                    if budget:
                        budget.check()
                    raise
                finally:
                    if guarded:
                        raw.set_progress_handler(None, 0)
                    try:
                        if "result" in locals():
                            result.close()
                    finally:
                        connection.rollback()

    def _iter_mysqlconnector(self, sql, params, batch_size):
        import re
        from security.sql_validator import _mask_quoted_and_reject_comments
        from agent.cancellation import check_cancelled
        from agent.runtime.execution_budget import active_budget
        masked = _mask_quoted_and_reject_comments(sql)
        matches = list(re.finditer(r"(?<!:):p(\d+)\b", masked))
        values = list(params or [])
        bound = [values[int(m[1])] for m in matches] if matches else values
        for match in reversed(matches):
            sql = sql[:match.start()] + "%s" + sql[match.end():]
        proxy = self.engine.raw_connection()
        raw = proxy.driver_connection
        cursor = None
        try:
            from config import ATLAS_DB_OPERATION_TIMEOUT_SECONDS
            raw.read_timeout = max(1, int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS))
            raw.rollback()
            raw.start_transaction(readonly=True)
            cursor = raw.cursor(buffered=False)
            cursor.execute(sql, tuple(bound))
            columns = list(cursor.column_names)
            while True:
                check_cancelled()
                budget = active_budget.get()
                if budget:
                    budget.check()
                records = cursor.fetchmany(batch_size)
                yield {"columns": columns, "rows": [dict(zip(columns, (make_json_safe(v) for v in row))) for row in records]}
                if not records:
                    break
        finally:
            if getattr(raw, "unread_result", False):
                # Never drain an unbounded abandoned result merely to return
                # its connection to the pool. Invalidate only this connection.
                proxy.invalidate()
            else:
                try:
                    if cursor:
                        cursor.close()
                    raw.rollback()
                except Exception:
                    proxy.invalidate()
            proxy.close()

    def probe_text_values(
        self,
        table_name: str,
        column_name: str,
        values: list[str],
        limit: int = 12,
    ) -> list[str]:
        """Read-only, parameterized exact-match probe."""

        if not values:
            return []

        engine = self.engine  # Use your existing SQLAlchemy engine attribute

        metadata = MetaData()
        objects, _ = self._database_objects(inspect(engine))
        if table_name not in objects:
            raise ValueError("Unknown table in the selected database")
        namespace, physical_name, _is_view = objects[table_name]
        table = Table(
            physical_name,
            metadata,
            schema=namespace,
            autoload_with=engine,
        )

        if column_name not in table.c:
            raise ValueError("Unknown column")

        column = table.c[column_name]

        values = list(dict.fromkeys(
            str(v).casefold() for v in values
            if isinstance(v, str) and v.strip()
        ))[:limit]

        stmt = (
            select(func.lower(column))
            .where(
                func.lower(column).in_(
                    bindparam("probe_values", expanding=True)
                )
            )
            .distinct()
            .limit(limit)
        )

        with engine.connect() as conn:
            rows = conn.execute(
                stmt,
                {"probe_values": values},
            ).scalars().all()

        return [str(value) for value in rows if value is not None]

    
