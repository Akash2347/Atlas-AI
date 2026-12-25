"""User accounts for Atlas AI (Argon2id password hashing + legacy PBKDF2 auto-upgrade)."""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from config import (
    AMD_MODEL,
    DB_PATH,
    LLM_PROVIDER,
    SQL_PROVIDER_MODELS,
    SUPPORTED_SQL_PROVIDERS,
    is_bootstrap_admin_email,
)
from db.engine import DBIntegrityError, connect as db_connect, ensure_schema

EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]{2,}$")

PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8

# OWASP-recommended Argon2id parameters
_ARGON2 = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


class AuthError(Exception):
    """Raised with a message that is safe to show to the user."""


def is_valid_email(value: str) -> bool:
    return bool(value) and len(value) <= 254 and bool(EMAIL_RE.match(value.strip()))


def hash_password(password: str, salt: bytes | None = None) -> str:
    """Hash a password with Argon2id (never recoverable)."""
    return _ARGON2.hash(password)


def _verify_legacy_pbkdf2(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def verify_password(password: str, stored: str) -> bool:
    """Verify Argon2id hash (primary) or legacy PBKDF2-SHA256 hash (for migrated accounts)."""
    if not stored:
        return False
    if stored.startswith("$argon2"):
        try:
            return bool(_ARGON2.verify(stored, password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
    if stored.startswith("pbkdf2_sha256$"):
        return _verify_legacy_pbkdf2(password, stored)
    return False


def needs_password_rehash(stored: str) -> bool:
    if not stored or not stored.startswith("$argon2id$"):
        return True
    try:
        return bool(_ARGON2.check_needs_rehash(stored))
    except Exception:
        return True


# Constant-time dummy hash to equalize login timing when email does not exist.
_DUMMY_HASH = hash_password("not-a-real-password")


class UserStore:
    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        self._create_tables()

    def _connect(self):
        return db_connect(self.db_path)

    def _create_tables(self):
        ensure_schema(self.db_path)
        # Backfill legacy SQLite databases that predate the `role` or `sql_model` columns.
        with self._connect() as connection:
            if connection.dialect_name == "sqlite":
                columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
                if "sql_provider" not in columns:
                    connection.execute("ALTER TABLE users ADD COLUMN sql_provider TEXT NOT NULL DEFAULT 'amd'")
                if "sql_model" not in columns:
                    connection.execute("ALTER TABLE users ADD COLUMN sql_model TEXT")
                    connection.execute("UPDATE users SET sql_model = ? WHERE sql_model IS NULL", (AMD_MODEL,))
                if "role" not in columns:
                    connection.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'analyst'")

    @staticmethod
    def _public(row) -> dict:
        keys = row.keys()
        email = str(row["email"] or "")
        is_platform = bool(row["is_platform_admin"]) if "is_platform_admin" in keys else False
        is_org = (bool(row["is_org_admin"]) if "is_org_admin" in keys else False) or is_bootstrap_admin_email(email)
        return {
            "id": row["id"],
            "name": row["name"],
            "email": email,
            "role": row["role"] if "role" in keys and row["role"] else "analyst",
            "is_platform_admin": is_platform,
            "is_org_admin": is_org,
            "is_admin": bool(is_platform or is_org),
        }

    def count_users(self) -> int:
        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                # Not required during PostgreSQL signup (handled atomically by register_user)
                return int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            return int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])

    def create_user(self, name: str, email: str, password: str) -> tuple[dict, bool]:
        """Create an account with Argon2id password hashing. Returns (user, is_first_user)."""
        name = (name or "").strip()
        email = (email or "").strip().lower()

        if not name:
            raise AuthError("Please enter your name.")
        if not is_valid_email(email):
            raise AuthError("Please enter a valid email address.")
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise AuthError(
                f"Password must be at least {MIN_PASSWORD_LENGTH} characters."
            )

        now_iso = datetime.now().isoformat()
        provider = LLM_PROVIDER if LLM_PROVIDER in SUPPORTED_SQL_PROVIDERS else "amd"
        model = SQL_PROVIDER_MODELS.get(provider) or AMD_MODEL
        pw_hash = hash_password(password)

        try:
            with self._connect() as connection:
                if connection.dialect_name == "postgresql":
                    row = connection.execute(
                        "SELECT user_id, role, org_id, is_first FROM atlas_security.register_user(?, ?, ?, ?, ?, ?)",
                        (name, email, pw_hash, provider, model, now_iso),
                    ).fetchone()
                    is_first_pg = bool(row["is_first"])
                    is_org_pg = is_first_pg or is_bootstrap_admin_email(email)
                    return (
                        {
                            "id": int(row["user_id"]),
                            "name": name,
                            "email": email,
                            "role": row["role"],
                            "org_id": row["org_id"],
                            "is_platform_admin": is_first_pg,
                            "is_org_admin": is_org_pg,
                            "is_admin": bool(is_first_pg or is_org_pg),
                        },
                        is_first_pg,
                    )

                is_first = int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]) == 0
                role = "admin" if is_first else "analyst"
                default_org_id = "org_default"
                existing_org = connection.execute(
                    "SELECT id FROM organizations WHERE id = ?",
                    (default_org_id,),
                ).fetchone()
                if existing_org is None:
                    connection.execute(
                        """
                        INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at)
                        VALUES (?, ?, ?, 0, '{}', ?, ?)
                        """,
                        (default_org_id, "Default Workspace", "default-workspace", now_iso, now_iso),
                    )
                cursor = connection.execute(
                    "INSERT INTO users (name, email, password_hash, role, created_at, sql_provider, sql_model, "
                    "org_id, is_platform_admin, is_org_admin) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        name,
                        email,
                        pw_hash,
                        role,
                        now_iso,
                        provider,
                        model,
                        default_org_id,
                        1 if is_first else 0,
                        1 if is_first else 0,
                    ),
                )
                user_id = cursor.lastrowid
        except (DBIntegrityError, sqlite3.IntegrityError):
            raise AuthError("An account with this email already exists.")

        is_org = bool(is_first) or is_bootstrap_admin_email(email)
        return {
            "id": user_id,
            "name": name,
            "email": email,
            "role": role,
            "org_id": default_org_id,
            "is_platform_admin": bool(is_first),
            "is_org_admin": is_org,
            "is_admin": bool(is_first or is_org),
        }, is_first

    def authenticate(self, email: str, password: str) -> dict:
        email = (email or "").strip().lower()

        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                row = connection.execute(
                    "SELECT id, name, email, password_hash, role, org_id, "
                    "is_platform_admin, is_org_admin, access_revoked_at "
                    "FROM atlas_security.authenticate_lookup(?)",
                    (email,),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT * FROM users WHERE email = ?", (email,)
                ).fetchone()

        if row is None:
            verify_password(password or "", _DUMMY_HASH)
            raise AuthError("Incorrect email or password.")

        if "access_revoked_at" in row.keys() and row["access_revoked_at"]:
            verify_password(password or "", _DUMMY_HASH)
            raise AuthError("Your account access has been revoked.")

        stored_hash = row["password_hash"]
        if not verify_password(password or "", stored_hash):
            raise AuthError("Incorrect email or password.")

        # Transparently upgrade legacy PBKDF2 hashes (or outdated Argon2 params) to Argon2id on login
        if needs_password_rehash(stored_hash):
            try:
                new_hash = hash_password(password)
                with self._connect() as connection:
                    if connection.dialect_name == "postgresql":
                        connection.execute(
                            "SELECT atlas_security.upgrade_password_hash(?, ?, ?)",
                            (row["id"], stored_hash, new_hash),
                        )
                    else:
                        connection.execute(
                            "UPDATE users SET password_hash = ? WHERE id = ?",
                            (new_hash, row["id"]),
                        )
            except Exception:
                pass

        return self._public(row)

    def record_session(self, session_id: str, user_id: int, token: str, expires_at: str) -> None:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now_iso = datetime.now().isoformat()
        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                connection.execute(
                    "SELECT atlas_security.register_session(?, ?, ?, ?, ?)",
                    (session_id, int(user_id), token_hash, now_iso, expires_at),
                )
            else:
                connection.execute(
                    "INSERT INTO user_sessions (id, user_id, token_hash, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                    (session_id, int(user_id), token_hash, now_iso, expires_at),
                )

    def revoke_session_by_token(self, token: str, user_id: int | None = None) -> None:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now_iso = datetime.now().isoformat()
        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                connection.execute(
                    "SELECT atlas_security.revoke_session_with_tombstone(?, ?, ?)",
                    (token_hash, now_iso, int(user_id) if user_id is not None else None),
                )
                return
            updated = connection.execute(
                "UPDATE user_sessions SET revoked_at = ? WHERE token_hash = ? AND revoked_at IS NULL",
                (now_iso, token_hash),
            ).rowcount
            if not updated:
                existing = connection.execute(
                    "SELECT 1 FROM user_sessions WHERE token_hash = ? LIMIT 1",
                    (token_hash,),
                ).fetchone()
                if existing is None and user_id is not None:
                    # Insert a revoked tombstone so legacy or unrecorded tokens can never bypass logout.
                    connection.execute(
                        "INSERT INTO user_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (f"revoked-{token_hash[:24]}", int(user_id), token_hash, now_iso, now_iso, now_iso),
                    )

    def is_session_revoked(self, token: str) -> bool:
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                row = connection.execute(
                    "SELECT atlas_security.is_session_revoked(?)",
                    (token_hash,),
                ).fetchone()
                return bool(row and row[0])
            row = connection.execute(
                "SELECT revoked_at FROM user_sessions WHERE token_hash = ? LIMIT 1",
                (token_hash,),
            ).fetchone()
        return bool(row is not None and row["revoked_at"])

    def validate_session(self, token: str, fallback_user_id: int | None = None) -> dict | None:
        """Validate session token without db_system_context() and return current user profile."""
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as connection:
            if connection.dialect_name == "postgresql":
                row = connection.execute(
                    "SELECT id, name, email, role, org_id, is_platform_admin, is_org_admin "
                    "FROM atlas_security.validate_session(?)",
                    (token_hash,),
                ).fetchone()
                return dict(row) if row is not None else None
            rev = connection.execute(
                "SELECT revoked_at FROM user_sessions WHERE token_hash = ? LIMIT 1",
                (token_hash,),
            ).fetchone()
            if rev is not None and rev["revoked_at"]:
                return None
            if fallback_user_id is None:
                return None
            row = connection.execute(
                "SELECT id, name, email, role, org_id, is_platform_admin, is_org_admin "
                "FROM users WHERE id = ? AND access_revoked_at IS NULL",
                (int(fallback_user_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def sql_selection(self, user_id: int) -> dict:
        with self._connect() as connection:
            row = connection.execute("SELECT sql_provider, sql_model FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise AuthError("Please sign in again.")
            provider = str(row["sql_provider"] or "").strip().lower()
            model = str(row["sql_model"] or "").strip()
            if provider not in SUPPORTED_SQL_PROVIDERS:
                # Migrate obsolete persisted provider selections (e.g. nvidia/openai) to configured default.
                provider = LLM_PROVIDER if LLM_PROVIDER in SUPPORTED_SQL_PROVIDERS else "amd"
                model = SQL_PROVIDER_MODELS.get(provider) or AMD_MODEL
                connection.execute(
                    "UPDATE users SET sql_provider = ?, sql_model = ? WHERE id = ?",
                    (provider, model, user_id),
                )
            elif not model:
                model = SQL_PROVIDER_MODELS.get(provider) or (AMD_MODEL if provider == "amd" else "")
                if model:
                    connection.execute(
                        "UPDATE users SET sql_model = ? WHERE id = ?",
                        (model, user_id),
                    )
        return {"provider": provider, "model": model}

    def set_sql_selection(self, user_id: int, provider: str, model: str) -> dict:
        norm_provider = str(provider or "").strip().lower()
        norm_model = str(model or "").strip()
        if norm_provider not in SUPPORTED_SQL_PROVIDERS:
            raise AuthError("Unsupported AI provider. Choose AMD Token Lab or Google Gemini.")
        expected = SQL_PROVIDER_MODELS.get(norm_provider)
        if not expected or norm_model != expected:
            raise AuthError("That AI model selection is not available.")
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE users SET sql_provider = ?, sql_model = ? WHERE id = ?",
                (norm_provider, norm_model, user_id),
            ).rowcount
        if not updated:
            raise AuthError("Please sign in again.")
        return {"provider": norm_provider, "model": norm_model}
