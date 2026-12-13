from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
from uuid import uuid4

from auth.user_store import AuthError
from config import ACTIVE_SQL_SOURCE_TYPES, DB_PATH
from connectors.sqlalchemy_connector import DATABASE_TYPES, SQLAlchemyConnector
from email_service.crypto import decrypt, encrypt


class DatabaseStore:
    """Per-user registry of saved SQLAlchemy database connections.

    Credentials are encrypted at rest. Database names, hosts and labels are
    configuration data entered by the user; none are hardcoded.
    """

    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._create_tables()

    def _connect(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _create_tables(self):
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS database_connections (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    label TEXT NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL,
                    username TEXT NOT NULL,
                    database_name TEXT NOT NULL,
                    password_enc TEXT NOT NULL,
                    dialect TEXT NOT NULL DEFAULT 'mssql',
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, label)
                )
                """
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(database_connections)")}
            if "dialect" not in columns:
                # Historical entries predate dialect selection and were MySQL.
                connection.execute("ALTER TABLE database_connections ADD COLUMN dialect TEXT NOT NULL DEFAULT 'mysql'")

    @staticmethod
    def _public(row) -> dict:
        return {
            "id": row["id"],
            "label": row["label"],
            "host": row["host"],
            "port": row["port"],
            "username": row["username"],
            "database": row["database_name"],
            "dialect": row["dialect"],
            "supported": row["dialect"] in ACTIVE_SQL_SOURCE_TYPES,
        }

    def list_connections(self, user_id: int) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, label, host, port, username, database_name, dialect "
                "FROM database_connections WHERE user_id = ? "
                "ORDER BY created_at ASC, label ASC",
                (user_id,),
            ).fetchall()
        return [self._public(row) for row in rows]

    def add_connection(
        self,
        user_id: int,
        label: str,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        dialect: str = "mssql",
    ) -> dict:
        label = (label or "").strip()
        host = (host or "").strip()
        username = (username or "").strip()
        database = (database or "").strip()
        password = password or ""

        if not label:
            raise AuthError("A database label is required.")
        if dialect not in ACTIVE_SQL_SOURCE_TYPES:
            raise AuthError("This source type is disabled. Atlas supports Microsoft SQL Server and MySQL connections.")
        kind = DATABASE_TYPES.get(dialect)
        if kind is None:
            raise AuthError("Unsupported database type.")
        if kind["host"] and not host:
            raise AuthError("Database host is required.")
        windows_auth = dialect == "mssql" and not username and not password

        if kind["credentials"] and not windows_auth and not username:
            raise AuthError("Database username is required.")
        if not database:
            raise AuthError("Database name is required.")


        connection_id = str(uuid4())

        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO database_connections
                    (id, user_id, label, host, port, username,
                     database_name, password_enc, dialect, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        connection_id,
                        user_id,
                        label,
                        host,
                        int(port),
                        username,
                        database,
                        encrypt(password),
                        dialect,
                        datetime.now().isoformat(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            raise AuthError(
                "A database connection with this label already exists."
            ) from exc

        return {"id": connection_id, "label": label}

    def delete_connection(self, user_id: int, connection_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM database_connections WHERE id = ? AND user_id = ?",
                (connection_id, user_id),
            )

    def get_credentials(self, user_id: int, connection_id: str) -> dict:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM database_connections "
                "WHERE id = ? AND user_id = ?",
                (connection_id, user_id),
            ).fetchone()

        if row is None:
            raise AuthError("That database connection was not found.")

        return {
            "id": row["id"],
            "label": row["label"],
            "host": row["host"],
            "port": row["port"],
            "username": row["username"],
            "password": decrypt(row["password_enc"]),
            "database": row["database_name"],
            "dialect": row["dialect"],
        }

    def build_connector(self, user_id: int, connection_id: str) -> SQLAlchemyConnector:
        credentials = self.get_credentials(user_id, connection_id)
        if credentials["dialect"] not in ACTIVE_SQL_SOURCE_TYPES:
            raise AuthError("This saved source type is disabled. Its settings are preserved; Microsoft SQL Server and MySQL connections can be activated.")
        connector = SQLAlchemyConnector(
            credentials["host"],
            credentials["port"],
            credentials["username"],
            credentials["password"],
            credentials["database"],
            connection_id=credentials["id"],
            label=credentials["label"],
            dialect=credentials["dialect"],
        )
        return connector
