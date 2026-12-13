from __future__ import annotations

from typing import Any, Iterable

from mysql.connector import Error
import mysql.connector

from metadata.schema_inspector import make_json_safe


class SQLConnector:

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        connection_id: str | None = None,
        label: str | None = None,
    ):
        self.host = host
        self.port = int(port)
        self.username = username
        self.password = password
        self.database_name = database
        self.connection_id = connection_id or database
        self.label = label or database

    @property
    def config(self):
        return {
            "host": self.host,
            "port": self.port,
            "user": self.username,
            "password": self.password,
            "database": self.database_name,
        }

    def connect(self):
        return mysql.connector.connect(**self.config)

    def test_connection(self):
        connection = None
        cursor = None

        try:
            connection = self.connect()
            cursor = connection.cursor()
            cursor.execute("SELECT 1")
            cursor.fetchone()
            return True

        except Error as e:
            raise ConnectionError(
                f"MySQL connection failed: {e}"
            ) from e

        finally:
            if cursor:
                cursor.close()

            if connection and connection.is_connected():
                connection.close()

    def get_tables(self):

        connection = self.connect()
        cursor = connection.cursor()

        try:
            cursor.execute("SHOW TABLES")

            return [
                row[0]
                for row in cursor.fetchall()
            ]

        finally:
            cursor.close()
            connection.close()

    def get_columns(self, table):

        if table not in self.get_tables():
            raise ValueError(
                f"Table does not exist: {table}"
            )

        connection = self.connect()
        cursor = connection.cursor(dictionary=True)

        try:
            safe_table = table.replace("`", "``")

            cursor.execute(
                f"SHOW COLUMNS FROM `{safe_table}`"
            )

            return [
                {
                    "name": row["Field"],
                    "type": row["Type"],
                    "nullable": row["Null"] == "YES",
                    "default": row["Default"],
                    "key": row["Key"],
                    "extra": row["Extra"],
                }
                for row in cursor.fetchall()
            ]

        finally:
            cursor.close()
            connection.close()

    def get_row_count(self, table_name):

        if table_name not in self.get_tables():
            raise ValueError(
                f"Table does not exist: {table_name}"
            )

        safe_table = table_name.replace("`", "``")

        connection = self.connect()
        cursor = connection.cursor()

        try:
            cursor.execute(
                f"SELECT COUNT(*) FROM `{safe_table}`"
            )

            return int(
                cursor.fetchone()[0] or 0
            )

        finally:
            cursor.close()
            connection.close()

    def get_preview(self, table_name, limit=5):

        if table_name not in self.get_tables():
            raise ValueError(
                f"Table does not exist: {table_name}"
            )

        limit = max(1, min(int(limit), 10))
        safe_table = table_name.replace("`", "``")

        connection = self.connect()
        cursor = connection.cursor(dictionary=True)

        try:
            cursor.execute(
                f"""
                SELECT *
                FROM `{safe_table}`
                LIMIT {limit}
                """
            )

            return cursor.fetchall()

        finally:
            cursor.close()
            connection.close()

    def get_column_samples(
        self,
        table_name,
        column_name,
        limit=5
    ):

        columns = {
            column["name"]
            for column in self.get_columns(table_name)
        }

        if column_name not in columns:
            raise ValueError(
                f"Unknown column: {column_name}"
            )

        limit = max(1, min(int(limit), 10))

        safe_table = table_name.replace("`", "``")
        safe_column = column_name.replace("`", "``")

        connection = self.connect()
        cursor = connection.cursor()

        try:
            cursor.execute(
                f"""
                SELECT `{safe_column}`
                FROM `{safe_table}`
                WHERE `{safe_column}` IS NOT NULL
                LIMIT {limit}
                """
            )

            return [
                row[0]
                for row in cursor.fetchall()
            ]

        finally:
            cursor.close()
            connection.close()

    def get_schema_metadata(self) -> dict:
        """Read columns, keys, and declared FK constraints in two metadata calls.

        Never fetches table data; all names and relations come from MySQL itself.
        """
        connection = self.connect()
        cursor = connection.cursor(dictionary=True)
        try:
            cursor.execute(
                """SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE,
                          COLUMN_KEY, ORDINAL_POSITION
                   FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA = %s
                   ORDER BY TABLE_NAME, ORDINAL_POSITION""",
                (self.database_name,),
            )
            tables = {}
            for column in cursor.fetchall():
                table = tables.setdefault(column["TABLE_NAME"], {"columns": {}})
                table["columns"][column["COLUMN_NAME"]] = {
                    "type": column["COLUMN_TYPE"],
                    "nullable": column["IS_NULLABLE"] == "YES",
                    "primary_key": column["COLUMN_KEY"] == "PRI",
                }

            cursor.execute(
                """SELECT TABLE_NAME, COLUMN_NAME, REFERENCED_TABLE_NAME,
                          REFERENCED_COLUMN_NAME, CONSTRAINT_NAME,
                          ORDINAL_POSITION
                   FROM information_schema.KEY_COLUMN_USAGE
                   WHERE TABLE_SCHEMA = %s
                     AND REFERENCED_TABLE_NAME IS NOT NULL
                   ORDER BY TABLE_NAME, CONSTRAINT_NAME, ORDINAL_POSITION""",
                (self.database_name,),
            )
            grouped = {}
            for item in cursor.fetchall():
                key = (item["TABLE_NAME"], item["CONSTRAINT_NAME"])
                relationship = grouped.setdefault(key, {
                    "from_table": item["TABLE_NAME"],
                    "from_columns": [],
                    "to_table": item["REFERENCED_TABLE_NAME"],
                    "to_columns": [],
                })
                relationship["from_columns"].append(item["COLUMN_NAME"])
                relationship["to_columns"].append(item["REFERENCED_COLUMN_NAME"])
            version = getattr(connection, "get_server_info", lambda: None)()
            return {"tables": tables, "relationships": list(grouped.values()),
                    "server_version": version}
        finally:
            cursor.close()
            connection.close()

    def execute_select(
        self,
        sql: str,
        params: Iterable[Any] | None = None,
        max_rows: int | None = None,
    ):
        batches = self.iter_select(sql, params, batch_size=(max_rows + 1) if max_rows is not None else None)
        if max_rows is None:
            from agent.runtime.result_store import ResultStore
            result = ResultStore().materialize(batches)
            result["sql"] = sql
            return result
        try:
            first = next(batches)
            rows = first["rows"]
            return {"rows": rows[:max_rows], "columns": first["columns"], "row_count": min(len(rows), max_rows),
                    "truncated": len(rows) > max_rows, "sql": sql}
        finally:
            batches.close()

    def iter_select(self, sql, params=None, *, batch_size=None):
        """Execute a previously validated SELECT with server-side read-only mode."""
        from config import RESULT_BATCH_SIZE
        from agent.cancellation import check_cancelled
        from agent.runtime.execution_budget import active_budget
        budget = active_budget.get()
        batch_size = batch_size or RESULT_BATCH_SIZE
        connection = self.connect()
        cursor = None
        try:
            connection.start_transaction(readonly=True)
            cursor = connection.cursor(dictionary=True, buffered=False)
            cursor.execute(sql, tuple(params or ()))
            while True:
                check_cancelled()
                if budget:
                    budget.check()
                raw_rows = cursor.fetchmany(batch_size)
                rows = [{key: make_json_safe(value) for key, value in row.items()} for row in raw_rows]
                yield {"rows": rows, "columns": list(cursor.column_names)}
                if not raw_rows:
                    break
        finally:
            try:
                # Non-buffered cursors can have unread data after fetchmany;
                # disconnecting aborts the read-only transaction safely.
                if getattr(connection, "unread_result", False):
                    connection.close()
                else:
                    if cursor is not None:
                        cursor.close()
                    connection.rollback()
                    connection.close()
            except Exception:
                connection.close()
