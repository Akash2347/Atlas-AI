"""User accounts for the AI Data Analyst (SQLite, stdlib-only hashing)."""
from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3

from config import DB_PATH, LLM_PROVIDER, NVIDIA_MODEL, SQL_PROVIDER_MODELS

EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]{2,}$")

PBKDF2_ITERATIONS = 600_000
MIN_PASSWORD_LENGTH = 8


class AuthError(Exception):
    """Raised with a message that is safe to show to the user."""


def is_valid_email(value: str) -> bool:
    return bool(value) and len(value) <= 254 and bool(EMAIL_RE.match(value.strip()))


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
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


# Used to keep login timing similar whether or not the email exists.
_DUMMY_HASH = hash_password("not-a-real-password")


class UserStore:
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
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    sql_provider TEXT NOT NULL DEFAULT 'nvidia',
                    sql_model TEXT NOT NULL
                )
                """
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
            if "sql_provider" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN sql_provider TEXT NOT NULL DEFAULT 'nvidia'")
            if "sql_model" not in columns:
                connection.execute("ALTER TABLE users ADD COLUMN sql_model TEXT")
                connection.execute("UPDATE users SET sql_model = ? WHERE sql_model IS NULL", (NVIDIA_MODEL,))

    @staticmethod
    def _public(row) -> dict:
        return {"id": row["id"], "name": row["name"], "email": row["email"]}

    def count_users(self) -> int:
        with self._connect() as connection:
            return connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create_user(self, name: str, email: str, password: str) -> tuple[dict, bool]:
        """Create an account. Returns (user, is_first_user)."""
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

        is_first = self.count_users() == 0

        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO users (name, email, password_hash, created_at, sql_provider, sql_model) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (name, email, hash_password(password), datetime.now().isoformat(),
                     LLM_PROVIDER if LLM_PROVIDER in SQL_PROVIDER_MODELS else "nvidia",
                     SQL_PROVIDER_MODELS.get(LLM_PROVIDER) or NVIDIA_MODEL),
                )
                user_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            raise AuthError("An account with this email already exists.")

        return {"id": user_id, "name": name, "email": email}, is_first

    def authenticate(self, email: str, password: str) -> dict:
        email = (email or "").strip().lower()

        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE email = ?", (email,)
            ).fetchone()

        if row is None:
            verify_password(password or "", _DUMMY_HASH)
            raise AuthError("Incorrect email or password.")

        if not verify_password(password or "", row["password_hash"]):
            raise AuthError("Incorrect email or password.")

        return self._public(row)

    def sql_selection(self, user_id: int) -> dict:
        with self._connect() as connection:
            row = connection.execute("SELECT sql_provider, sql_model FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            raise AuthError("Please sign in again.")
        return {"provider": row["sql_provider"], "model": row["sql_model"]}

    def set_sql_selection(self, user_id: int, provider: str, model: str) -> dict:
        expected = SQL_PROVIDER_MODELS.get(provider)
        if not expected or model != expected:
            raise AuthError("That AI model selection is not available.")
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE users SET sql_provider = ?, sql_model = ? WHERE id = ?",
                (provider, model, user_id),
            ).rowcount
        if not updated:
            raise AuthError("Please sign in again.")
        return {"provider": provider, "model": model}
