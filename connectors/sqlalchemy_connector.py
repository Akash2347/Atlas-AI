"""Dialect-aware, read-only SQLAlchemy connection adapter.

The database schema is always inspected from the actual connected engine.
Connection-type-specific configuration belongs in a registry, never in plans.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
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
                 label: str | None = None, dialect: str = "mysql"):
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
            self.engine = create_engine(URL.create(
                drivername=driver, username=self.username, password=self.password,
                host=self.host, port=self.port or (None if automatic_instance_port else kind["port"]), database=service_database,
                query=url_options,
            ), pool_pre_ping=True, hide_parameters=True,
                connect_args=self._connection_safeguards(dialect))

    @staticmethod
    def _connection_safeguards(dialect):
        from config import ATLAS_DB_CONNECT_TIMEOUT_SECONDS, ATLAS_DB_OPERATION_TIMEOUT_SECONDS
        return {"mysql": {"connection_timeout": ATLAS_DB_CONNECT_TIMEOUT_SECONDS,
                          "read_timeout": int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS),
                          "write_timeout": int(ATLAS_DB_OPERATION_TIMEOUT_SECONDS)},
                "mssql": {"timeout": ATLAS_DB_CONNECT_TIMEOUT_SECONDS}}.get(dialect, {})

    def close(self):
        from metadata.schema_metadata_cache import invalidate_schema_metadata
        invalidate_schema_metadata(self)
        self.engine.dispose()

    def get_schema_fingerprint(self) -> str | None:
        """Return a lightweight live schema version/fingerprint for safe metadata caching.

        Returns None if the dialect is unsupported or probing fails, which forces
        SchemaMetadataCache to fall back safely to fresh full reflection.
        """
        from metadata.schema_metadata_cache import hash_fingerprint_parts
        try:
            if self.dialect == "sqlite":
                stat = os.stat(self.database_name)
                with self.engine.connect() as conn:
                    schema_ver = conn.exec_driver_sql("PRAGMA schema_version").scalar()
                return hash_fingerprint_parts("sqlite", schema_ver, stat.st_mtime_ns, stat.st_size)
            if self.dialect == "postgresql":
                with self.engine.connect() as conn:
                    row = conn.exec_driver_sql(
                        "SELECT COUNT(*), COALESCE(MAX(c.oid), 0), "
                        "(SELECT COUNT(*) FROM information_schema.columns "
                        " WHERE table_schema NOT IN ('pg_catalog', 'information_schema')) "
                        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE c.relkind IN ('r','v','m','f','p') "
                        "AND n.nspname NOT IN ('pg_catalog', 'information_schema')"
                    ).fetchone()
                return hash_fingerprint_parts("postgresql", *(row or ()))
            if self.dialect == "mysql":
                with self.engine.connect() as conn:
                    row = conn.exec_driver_sql(
                        "SELECT COUNT(*), COALESCE(MAX(UPDATE_TIME), ''), "
                        "(SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE()) "
                        "FROM information_schema.tables WHERE table_schema = DATABASE()"
                    ).fetchone()
                return hash_fingerprint_parts("mysql", *(row or ()))
            if self.dialect == "mssql":
                with self.engine.connect() as conn:
                    row = conn.exec_driver_sql(
                        "SELECT COUNT(*), COALESCE(CONVERT(varchar(30), MAX(modify_date), 126), ''), "
                        "(SELECT COUNT(*) FROM sys.columns) "
                        "FROM sys.objects WHERE type IN ('U','V')"
                    ).fetchone()
                return hash_fingerprint_parts("mssql", *(row or ()))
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

    def get_schema_metadata(self) -> dict:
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

    
