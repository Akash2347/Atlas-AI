"""Per-user saved email accounts (used as the sender when emailing results)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3

from auth.user_store import AuthError, is_valid_email
from config import DB_PATH
from email_service.crypto import decrypt, encrypt

# domain -> (smtp host, port)
SMTP_PRESETS = {
    "gmail.com": ("smtp.gmail.com", 587),
    "googlemail.com": ("smtp.gmail.com", 587),
    "outlook.com": ("smtp.office365.com", 587),
    "hotmail.com": ("smtp.office365.com", 587),
    "live.com": ("smtp.office365.com", 587),
    "office365.com": ("smtp.office365.com", 587),
    "yahoo.com": ("smtp.mail.yahoo.com", 587),
    "yahoo.in": ("smtp.mail.yahoo.com", 587),
    "icloud.com": ("smtp.mail.me.com", 587),
    "zoho.com": ("smtp.zoho.com", 587),
}


def guess_smtp(email: str) -> tuple[str, int]:
    domain = email.rsplit("@", 1)[-1].lower()
    return SMTP_PRESETS.get(domain, (f"smtp.{domain}", 587))


class EmailAccountStore:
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
                CREATE TABLE IF NOT EXISTS email_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    email TEXT NOT NULL,
                    smtp_host TEXT NOT NULL,
                    smtp_port INTEGER NOT NULL,
                    password_enc TEXT NOT NULL,
                    is_default INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    UNIQUE (user_id, email)
                )
                """
            )

    @staticmethod
    def _public(row) -> dict:
        # The password is intentionally never included here.
        return {
            "id": row["id"],
            "email": row["email"],
            "smtp_host": row["smtp_host"],
            "smtp_port": row["smtp_port"],
            "is_default": bool(row["is_default"]),
        }

    def list_accounts(self, user_id: int) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM email_accounts WHERE user_id = ? "
                "ORDER BY is_default DESC, id ASC",
                (user_id,),
            ).fetchall()
        return [self._public(row) for row in rows]

    def add_account(
        self,
        user_id: int,
        email: str,
        password: str,
        smtp_host: str = "",
        smtp_port: int | None = None,
    ) -> dict:
        email = (email or "").strip().lower()
        password = (password or "").replace(" ", "")  # app passwords are shown in groups

        if not is_valid_email(email):
            raise AuthError("Please enter a valid email address.")
        if not password:
            raise AuthError("Please enter the app password for this email.")

        guessed_host, guessed_port = guess_smtp(email)
        smtp_host = (smtp_host or "").strip() or guessed_host
        smtp_port = int(smtp_port or guessed_port)

        is_first = len(self.list_accounts(user_id)) == 0

        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO email_accounts (user_id, email, smtp_host, smtp_port, "
                    "password_enc, is_default, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        user_id,
                        email,
                        smtp_host,
                        smtp_port,
                        encrypt(password),
                        1 if is_first else 0,
                        datetime.now().isoformat(),
                    ),
                )
                account_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            raise AuthError("This email is already saved.")

        return {"id": account_id, "email": email}

    def get_credentials(self, user_id: int, account_id: int) -> dict:
        """Return SMTP credentials (decrypted). Only for the owning user."""
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM email_accounts WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            ).fetchone()

        if row is None:
            raise AuthError("That email account was not found.")

        return {
            "email": row["email"],
            "smtp_host": row["smtp_host"],
            "smtp_port": row["smtp_port"],
            "password": decrypt(row["password_enc"]),
        }

    def set_default(self, user_id: int, account_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE email_accounts SET is_default = 0 WHERE user_id = ?",
                (user_id,),
            )
            connection.execute(
                "UPDATE email_accounts SET is_default = 1 WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            )

    def delete_account(self, user_id: int, account_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM email_accounts WHERE id = ? AND user_id = ?",
                (account_id, user_id),
            )
            remaining = connection.execute(
                "SELECT id FROM email_accounts WHERE user_id = ? "
                "AND is_default = 1",
                (user_id,),
            ).fetchone()
            if remaining is None:
                # Promote the oldest remaining account to default.
                connection.execute(
                    "UPDATE email_accounts SET is_default = 1 WHERE id = ("
                    "SELECT id FROM email_accounts WHERE user_id = ? "
                    "ORDER BY id ASC LIMIT 1)",
                    (user_id,),
                )
