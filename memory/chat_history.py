from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3


class ChatHistory:

    def __init__(self, db_path="data/chat_history.db"):
        self.db_path = Path(db_path)

        self.db_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self._create_tables()

    # =========================================================
    # DATABASE CONNECTION
    # =========================================================

    def _connect(self):
        connection = sqlite3.connect(
            self.db_path
        )

        connection.row_factory = sqlite3.Row

        return connection

    # =========================================================
    # CREATE TABLES
    # =========================================================

    def _create_tables(self):

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS chats (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL DEFAULT 'New Chat',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                result_json TEXT,
                plan_json TEXT,
                created_at TEXT NOT NULL,

                FOREIGN KEY (chat_id)
                REFERENCES chats(id)
                ON DELETE CASCADE
            )
            """
        )

        # Migration: chats created before login existed have no owner.
        columns = [
            row[1]
            for row in cursor.execute("PRAGMA table_info(chats)")
        ]

        if "user_id" not in columns:
            cursor.execute(
                "ALTER TABLE chats ADD COLUMN user_id INTEGER"
            )

        connection.commit()
        connection.close()

    # =========================================================
    # OWNERSHIP HELPERS
    # =========================================================

    def chat_belongs_to(self, chat_id, user_id):

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            "SELECT 1 FROM chats WHERE id = ? AND user_id = ?",
            (chat_id, user_id),
        )

        owned = cursor.fetchone() is not None

        connection.close()

        return owned

    def claim_orphan_chats(self, user_id):
        """Assign pre-login chats to the first registered user."""

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            "UPDATE chats SET user_id = ? WHERE user_id IS NULL",
            (user_id,),
        )

        connection.commit()
        connection.close()

    # =========================================================
    # CREATE CHAT
    # =========================================================

    def create_chat(self, title="New Chat", user_id=None):

        now = datetime.now().isoformat()

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            INSERT INTO chats (
                title,
                created_at,
                updated_at,
                user_id
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                title,
                now,
                now,
                user_id,
            ),
        )

        chat_id = cursor.lastrowid

        connection.commit()
        connection.close()

        return chat_id

    # =========================================================
    # ADD MESSAGE
    # =========================================================

    def add_message(
        self,
        chat_id,
        role,
        content,
        result=None,
        plan=None,
    ):

        now = datetime.now().isoformat()

        # -----------------------------------------
        # Convert result to JSON
        # -----------------------------------------

        result_json = None

        if result is not None:
            try:
                result_json = json.dumps(
                    result,
                    default=str,
                )
            except Exception:
                result_json = None

        # -----------------------------------------
        # Convert plan to JSON
        # -----------------------------------------

        plan_json = None

        if plan is not None:
            try:

                if hasattr(plan, "model_dump"):
                    plan_data = plan.model_dump()

                elif hasattr(plan, "dict"):
                    plan_data = plan.dict()

                elif isinstance(plan, dict):
                    plan_data = plan

                else:
                    plan_data = {
                        "value": str(plan)
                    }

                plan_json = json.dumps(
                    plan_data,
                    default=str,
                )

            except Exception:
                plan_json = None

        # -----------------------------------------
        # Insert message
        # -----------------------------------------

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            INSERT INTO messages (
                chat_id,
                role,
                content,
                result_json,
                plan_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                role,
                content,
                result_json,
                plan_json,
                now,
            ),
        )

        # -----------------------------------------
        # Update chat timestamp
        # -----------------------------------------

        cursor.execute(
            """
            UPDATE chats
            SET updated_at = ?
            WHERE id = ?
            """,
            (
                now,
                chat_id,
            ),
        )

        connection.commit()
        connection.close()

    # =========================================================
    # GET ONLY REAL CHATS
    # =========================================================

    def get_chats(self, user_id):

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            SELECT
                c.id,
                c.title,
                c.created_at,
                c.updated_at
            FROM chats c
            WHERE c.user_id = ?
            AND EXISTS (
                SELECT 1
                FROM messages m
                WHERE m.chat_id = c.id
            )
            ORDER BY c.updated_at DESC
            """,
            (user_id,),
        )

        chats = cursor.fetchall()

        connection.close()

        return chats

    # =========================================================
    # GET MESSAGES
    # =========================================================

    def get_messages(self, chat_id, user_id=None):

        # When user_id is given, only the owner may read the chat.
        if user_id is not None and not self.chat_belongs_to(
            chat_id,
            user_id,
        ):
            return []

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            SELECT
                id,
                role,
                content,
                result_json,
                plan_json,
                created_at
            FROM messages
            WHERE chat_id = ?
            ORDER BY id ASC
            """,
            (chat_id,),
        )

        rows = cursor.fetchall()

        connection.close()

        messages = []

        for row in rows:

            result = None
            plan = None

            # -----------------------------------------
            # Restore result
            # -----------------------------------------

            if row["result_json"]:

                try:
                    result = json.loads(
                        row["result_json"]
                    )
                except Exception:
                    result = None

            # -----------------------------------------
            # Restore plan
            # -----------------------------------------

            if row["plan_json"]:

                try:
                    plan = json.loads(
                        row["plan_json"]
                    )
                except Exception:
                    plan = None

            messages.append(
                {
                    "id": row["id"],
                    "role": row["role"],
                    "content": row["content"],
                    "result": result,
                    "plan": plan,
                    "created_at": row["created_at"],
                }
            )

        return messages

    # =========================================================
    # RENAME CHAT
    # =========================================================

    def rename_chat(
        self,
        chat_id,
        title,
    ):

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            UPDATE chats
            SET title = ?
            WHERE id = ?
            """,
            (
                title,
                chat_id,
            ),
        )

        connection.commit()
        connection.close()

    # =========================================================
    # DELETE CHAT
    # =========================================================

    def delete_chat(self, chat_id):

        connection = self._connect()
        cursor = connection.cursor()

        cursor.execute(
            """
            DELETE FROM messages
            WHERE chat_id = ?
            """,
            (chat_id,),
        )

        cursor.execute(
            """
            DELETE FROM chats
            WHERE id = ?
            """,
            (chat_id,),
        )

        connection.commit()
        connection.close()
