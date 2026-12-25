from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
import sqlite3
from uuid import uuid4

from auth.user_store import AuthError
from config import ACTIVE_SQL_SOURCE_TYPES, DB_PATH
from connectors.sqlalchemy_connector import DATABASE_TYPES, SQLAlchemyConnector
from db.engine import DBIntegrityError, connect as db_connect, ensure_schema
from email_service.crypto import decrypt, encrypt


def compute_target_fingerprint(dialect: str, host: str, port: int, database: str, schema_name: str = "") -> str:
    """Stable hash of the physical database target (excludes editable display label and credentials)."""
    normalized = "|".join([
        (dialect or "").strip().lower(),
        (host or "").strip().lower(),
        str(int(port or 0)),
        (database or "").strip().lower(),
        (schema_name or "").strip().lower(),
    ])
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


class DatabaseStore:
    """Per-user registry of saved SQLAlchemy database connections.

    Credentials are encrypted at rest. Database names, hosts and labels are
    configuration data entered by the user; none are hardcoded.
    """

    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        self._create_tables()

    def _connect(self):
        return db_connect(self.db_path)

    def _create_tables(self):
        ensure_schema(self.db_path)
        with self._connect() as connection:
            if connection.dialect_name == "sqlite":
                columns = {row[1] for row in connection.execute("PRAGMA table_info(database_connections)")}
                if "dialect" not in columns:
                    connection.execute("ALTER TABLE database_connections ADD COLUMN dialect TEXT NOT NULL DEFAULT 'mysql'")
                if "schema_name" not in columns:
                    connection.execute("ALTER TABLE database_connections ADD COLUMN schema_name TEXT NOT NULL DEFAULT ''")
                if "target_fingerprint" not in columns:
                    connection.execute("ALTER TABLE database_connections ADD COLUMN target_fingerprint TEXT NOT NULL DEFAULT ''")
                if "updated_at" not in columns:
                    connection.execute("ALTER TABLE database_connections ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
            # Backfill target_fingerprint non-destructively for existing connections.
            rows = connection.execute(
                "SELECT id, dialect, host, port, database_name, schema_name, target_fingerprint FROM database_connections"
            ).fetchall()
            for row in rows:
                if not row["target_fingerprint"]:
                    fp = compute_target_fingerprint(
                        row["dialect"], row["host"], row["port"], row["database_name"], row["schema_name"] or ""
                    )
                    connection.execute(
                        "UPDATE database_connections SET target_fingerprint = ? WHERE id = ?",
                        (fp, row["id"]),
                    )

    @staticmethod
    def _public(row) -> dict:
        keys = row.keys()
        schema_name = row["schema_name"] if "schema_name" in keys else ""
        target_fp = row["target_fingerprint"] if "target_fingerprint" in keys else ""
        if not target_fp:
            target_fp = compute_target_fingerprint(
                row["dialect"], row["host"], row["port"], row["database_name"], schema_name or ""
            )
        auth_mode = "windows" if (row["dialect"] == "mssql" and not row["username"]) else "sql"
        return {
            "id": row["id"],
            "label": row["label"],
            "host": row["host"],
            "port": row["port"],
            "username": row["username"],
            "database": row["database_name"],
            "schema_name": schema_name or "",
            "dialect": row["dialect"],
            "auth_mode": auth_mode,
            "target_fingerprint": target_fp,
            "supported": row["dialect"] in ACTIVE_SQL_SOURCE_TYPES,
        }

    def list_connections(self, user_id: int) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT id, label, host, port, username, database_name, schema_name, dialect, target_fingerprint "
                "FROM database_connections WHERE user_id = ? "
                "ORDER BY created_at ASC, label ASC",
                (user_id,),
            ).fetchall()
        return [self._public(row) for row in rows]

    @staticmethod
    def _validate_fields(
        label: str,
        host: str,
        port: int,
        username: str,
        password: str,
        database: str,
        dialect: str,
        schema_name: str = "",
        auth_mode: str | None = None,
    ) -> dict:
        label = (label or "").strip()
        host = (host or "").strip()
        username = (username or "").strip()
        database = (database or "").strip()
        schema_name = (schema_name or "").strip()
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
        try:
            port_int = int(port)
        except (TypeError, ValueError) as exc:
            raise AuthError("Database port must be a valid integer between 0 and 65535.") from exc
        if not (0 <= port_int <= 65535):
            raise AuthError("Database port must be between 0 and 65535.")

        windows_auth = dialect == "mssql" and (
            auth_mode == "windows" or (auth_mode is None and not username and not password)
        )
        if windows_auth:
            username = ""
            password = ""
        if kind["credentials"] and not windows_auth and not username:
            raise AuthError("Database username is required.")
        if not database:
            raise AuthError("Database name is required.")

        return {
            "label": label,
            "host": host,
            "port": port_int,
            "username": username,
            "password": password,
            "database": database,
            "schema_name": schema_name,
            "dialect": dialect,
            "windows_auth": windows_auth,
            "target_fingerprint": compute_target_fingerprint(dialect, host, port_int, database, schema_name),
        }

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
        schema_name: str = "",
        *,
        org_id: str | None = None,
        registry_id: str | None = None,
        canonical_db_id: str | None = None,
    ) -> dict:
        clean = self._validate_fields(label, host, port, username, password, database, dialect, schema_name=schema_name)
        connection_id = str(uuid4())
        now = datetime.now().isoformat()

        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO database_connections
                    (id, user_id, org_id, registry_id, canonical_db_id, label, host, port, username,
                     database_name, schema_name, password_enc, dialect,
                     target_fingerprint, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        connection_id,
                        user_id,
                        org_id,
                        registry_id,
                        canonical_db_id,
                        clean["label"],
                        clean["host"],
                        clean["port"],
                        clean["username"],
                        clean["database"],
                        clean["schema_name"],
                        encrypt(clean["password"]),
                        clean["dialect"],
                        clean["target_fingerprint"],
                        now,
                        now,
                    ),
                )
        except (DBIntegrityError, sqlite3.IntegrityError) as exc:
            raise AuthError(
                "A database connection with this label already exists."
            ) from exc

        return {
            "id": connection_id,
            "label": clean["label"],
            "target_fingerprint": clean["target_fingerprint"],
            "org_id": org_id,
            "registry_id": registry_id,
            "canonical_db_id": canonical_db_id,
        }

    def update_connection(
        self,
        user_id: int,
        connection_id: str,
        *,
        label: str,
        host: str,
        port: int,
        username: str,
        password: str | None,
        database: str,
        dialect: str,
        schema_name: str = "",
        auth_mode: str | None = None,
        org_id: str | None = None,
        registry_id: str | None = None,
        canonical_db_id: str | None = None,
    ) -> dict:
        existing = self.get_credentials(user_id, connection_id)
        # Preserve stored password unless a replacement password is supplied or switching to Windows auth.
        if dialect == "mssql" and auth_mode == "windows":
            resolved_password = ""
            resolved_username = ""
        else:
            resolved_username = username
            resolved_password = existing["password"] if (password is None or password == "") else password

        clean = self._validate_fields(
            label, host, port, resolved_username, resolved_password, database, dialect,
            schema_name=schema_name, auth_mode=auth_mode,
        )
        old_fp = existing.get("target_fingerprint") or compute_target_fingerprint(
            existing["dialect"], existing["host"], existing["port"], existing["database"], existing.get("schema_name", "")
        )
        target_changed = clean["target_fingerprint"] != old_fp
        resolved_org_id = org_id if org_id is not None else existing.get("org_id")
        resolved_registry_id = registry_id if registry_id is not None else existing.get("registry_id")
        resolved_canonical_id = canonical_db_id if canonical_db_id is not None else existing.get("canonical_db_id")
        now = datetime.now().isoformat()

        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    UPDATE database_connections
                    SET org_id = ?, registry_id = ?, canonical_db_id = ?,
                        label = ?, host = ?, port = ?, username = ?, database_name = ?,
                        schema_name = ?, password_enc = ?, dialect = ?, target_fingerprint = ?, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        resolved_org_id,
                        resolved_registry_id,
                        resolved_canonical_id,
                        clean["label"],
                        clean["host"],
                        clean["port"],
                        clean["username"],
                        clean["database"],
                        clean["schema_name"],
                        encrypt(clean["password"]),
                        clean["dialect"],
                        clean["target_fingerprint"],
                        now,
                        connection_id,
                        user_id,
                    ),
                )
                row = connection.execute(
                    "SELECT id, label, host, port, username, database_name, schema_name, dialect, target_fingerprint "
                    "FROM database_connections WHERE id = ? AND user_id = ?",
                    (connection_id, user_id),
                ).fetchone()
        except (DBIntegrityError, sqlite3.IntegrityError) as exc:
            raise AuthError("A database connection with this label already exists.") from exc

        public = self._public(row)
        public["target_changed"] = target_changed
        public["previous_target_fingerprint"] = old_fp
        return public

    def build_ephemeral_connector(
        self,
        *,
        user_id: int,
        label: str,
        host: str,
        port: int,
        username: str,
        password: str | None,
        database: str,
        dialect: str,
        schema_name: str = "",
        auth_mode: str | None = None,
        existing_connection_id: str | None = None,
    ) -> SQLAlchemyConnector:
        """Build an unsaved connector to test edited or new connection parameters safely."""
        resolved_password = password or ""
        resolved_username = username or ""
        if existing_connection_id and (password is None or password == "") and not (dialect == "mssql" and auth_mode == "windows"):
            existing = self.get_credentials(user_id, existing_connection_id)
            resolved_password = existing["password"]
        clean = self._validate_fields(
            label or "Connection Test", host, port, resolved_username, resolved_password,
            database, dialect, schema_name=schema_name, auth_mode=auth_mode,
        )
        return SQLAlchemyConnector(
            clean["host"],
            clean["port"],
            clean["username"],
            clean["password"],
            clean["database"],
            connection_id=existing_connection_id or "test",
            label=clean["label"],
            dialect=clean["dialect"],
        )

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

        keys = row.keys()
        schema_name = (row["schema_name"] if "schema_name" in keys else "") or ""
        target_fp = (row["target_fingerprint"] if "target_fingerprint" in keys else "") or compute_target_fingerprint(
            row["dialect"], row["host"], row["port"], row["database_name"], schema_name
        )
        return {
            "id": row["id"],
            "org_id": row["org_id"] if "org_id" in keys else None,
            "registry_id": row["registry_id"] if "registry_id" in keys else None,
            "canonical_db_id": row["canonical_db_id"] if "canonical_db_id" in keys else None,
            "label": row["label"],
            "host": row["host"],
            "port": row["port"],
            "username": row["username"],
            "password": decrypt(row["password_enc"]),
            "database": row["database_name"],
            "schema_name": schema_name,
            "dialect": row["dialect"],
            "target_fingerprint": target_fp,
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
