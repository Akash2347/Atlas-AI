"""Persistent multi-user storage for Atlas BI Dashboards, versions, permissions, and profile cache.

Stores dashboard metadata, definitions, versions, widget specs, layouts, filters,
permissions, refresh history, and isolated profiling cache inside the existing
SQLite application database (DB_PATH), separate from ResultStore row snapshots.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
from uuid import uuid4

from config import DB_PATH
from db.engine import connect as db_connect, ensure_schema

_ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}


class DashboardAccessError(PermissionError):
    """Raised when a user lacks permission to access or modify a dashboard."""


class DashboardNotFoundError(KeyError):
    """Raised when a dashboard or version does not exist."""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, default=str, ensure_ascii=False)


def _json_loads(raw: str | None, default: Any):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


class DashboardStore:
    """Owner- and tenant-isolated persistent repository for BI Dashboards."""

    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        self._create_tables()

    def _connect(self):
        return db_connect(self.db_path)

    def _create_tables(self) -> None:
        ensure_schema(self.db_path)
        self._ensure_intelligence_tables()

    def _ensure_intelligence_tables(self) -> None:
        with self._connect() as conn:
            if conn.dialect_name == "postgresql":
                # PostgreSQL DDL is owned exclusively by `atlas_migrator` via Alembic.
                return
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dashboard_intelligence_cache (
                    dashboard_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    cache_key TEXT NOT NULL,
                    algorithm_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    stale INTEGER NOT NULL DEFAULT 0,
                    generated_at TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (dashboard_id, user_id, cache_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS dashboard_intelligence_dismissals (
                    dashboard_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    recommendation_id TEXT NOT NULL,
                    dismissed_at TEXT NOT NULL,
                    PRIMARY KEY (dashboard_id, user_id, recommendation_id)
                )
                """
            )

    # =========================================================
    # AUTHORIZATION
    # =========================================================

    def get_user_role(self, dashboard_id: str, user_id: int, *, tenant_id: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_user_id, tenant_id FROM dashboards WHERE id = ? AND deleted_at IS NULL",
                (str(dashboard_id),),
            ).fetchone()
            if row is None:
                return None
            if tenant_id is not None and str(row["tenant_id"]) != str(tenant_id):
                return None
            if int(row["owner_user_id"]) == int(user_id):
                return "owner"
            perm = conn.execute(
                "SELECT role FROM dashboard_permissions WHERE dashboard_id = ? AND user_id = ?",
                (str(dashboard_id), int(user_id)),
            ).fetchone()
            return str(perm["role"]) if perm else None

    def authorize(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        required_role: str = "viewer",
        tenant_id: str | None = None,
    ) -> str:
        role = self.get_user_role(dashboard_id, user_id, tenant_id=tenant_id)
        if role is None:
            raise DashboardAccessError("Dashboard not found or access denied.")
        if _ROLE_RANK.get(role, 0) < _ROLE_RANK.get(required_role, 1):
            raise DashboardAccessError("You do not have permission to modify this dashboard.")
        return role

    def grant_permission(
        self,
        dashboard_id: str,
        acting_user_id: int,
        target_user_id: int,
        role: str = "viewer",
    ) -> None:
        if role not in _ROLE_RANK or role == "owner":
            raise ValueError("Role must be 'viewer' or 'editor'.")
        self.authorize(dashboard_id, acting_user_id, required_role="owner")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_permissions (dashboard_id, user_id, role, granted_by, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(dashboard_id, user_id) DO UPDATE SET role = excluded.role, granted_by = excluded.granted_by
                """,
                (str(dashboard_id), int(target_user_id), role, int(acting_user_id), _utc_now_iso()),
            )

    def revoke_permission(self, dashboard_id: str, acting_user_id: int, target_user_id: int) -> None:
        self.authorize(dashboard_id, acting_user_id, required_role="owner")
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM dashboard_permissions WHERE dashboard_id = ? AND user_id = ?",
                (str(dashboard_id), int(target_user_id)),
            )

    # =========================================================
    # DASHBOARD CRUD & VERSIONING
    # =========================================================

    def create_dashboard(
        self,
        *,
        owner_user_id: int,
        title: str,
        description: str = "",
        source_ids: list[str] | None = None,
        definition: dict[str, Any],
        widgets: list[dict[str, Any]],
        filters: list[dict[str, Any]] | None = None,
        layout: list[dict[str, Any]] | None = None,
        chat_id: int | None = None,
        message_id: int | None = None,
        request_id: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Idempotently persist a new dashboard and its v1 version + widgets."""
        effective_tenant = str(tenant_id or f"user:{owner_user_id}")
        now = _utc_now_iso()
        with self._connect() as conn:
            if request_id:
                existing = conn.execute(
                    "SELECT id FROM dashboards WHERE owner_user_id = ? AND request_id = ? AND deleted_at IS NULL",
                    (int(owner_user_id), str(request_id)),
                ).fetchone()
                if existing is not None:
                    return self.get_dashboard(str(existing["id"]), owner_user_id, tenant_id=effective_tenant)

            dashboard_id = str(uuid4())
            conn.execute(
                """
                INSERT INTO dashboards (
                    id, tenant_id, owner_user_id, chat_id, message_id, request_id,
                    title, description, source_ids_json, active_version, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    dashboard_id,
                    effective_tenant,
                    int(owner_user_id),
                    chat_id,
                    message_id,
                    str(request_id) if request_id else None,
                    str(title or "Analytics Dashboard")[:180],
                    str(description or "")[:1000],
                    _json_dumps(list(source_ids or [])),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO dashboard_versions (
                    dashboard_id, version_number, definition_json, filters_json,
                    layout_json, change_summary, created_by_user_id, created_at
                )
                VALUES (?, 1, ?, ?, ?, 'Initial dashboard creation', ?, ?)
                """,
                (
                    dashboard_id,
                    _json_dumps(definition),
                    _json_dumps(list(filters or [])),
                    _json_dumps(list(layout or [])),
                    int(owner_user_id),
                    now,
                ),
            )
            self._insert_widgets(conn, dashboard_id, 1, widgets, now)
            conn.execute(
                """
                INSERT OR IGNORE INTO dashboard_permissions (dashboard_id, user_id, role, granted_by, created_at)
                VALUES (?, ?, 'owner', ?, ?)
                """,
                (dashboard_id, int(owner_user_id), int(owner_user_id), now),
            )
        return self.get_dashboard(dashboard_id, owner_user_id, tenant_id=effective_tenant)

    def _insert_widgets(
        self,
        conn: sqlite3.Connection,
        dashboard_id: str,
        version_number: int,
        widgets: list[dict[str, Any]],
        now: str,
    ) -> None:
        for idx, widget in enumerate(widgets):
            widget_key = str(widget.get("widget_key") or widget.get("id") or f"w_{idx + 1}")
            row_id = f"{dashboard_id}:v{version_number}:{widget_key}"
            cfg = dict(widget.get("config") or {})
            src_sem = widget.get("_source_column_semantics") or widget.get("column_semantics")
            if isinstance(src_sem, dict) and src_sem:
                cfg["source_column_semantics"] = src_sem
            conn.execute(
                """
                INSERT INTO dashboard_widgets (
                    id, dashboard_id, version_number, widget_key, widget_type, title,
                    question, source_id, sql_text, sql_parameters_json, dialect,
                    visualization_json, config_json, layout_json, drilldown_json,
                    last_result_id, last_status, last_error, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    dashboard_id,
                    version_number,
                    widget_key,
                    str(widget.get("widget_type") or "chart"),
                    str(widget.get("title") or f"Widget {idx + 1}")[:180],
                    str(widget.get("question") or "")[:1000],
                    str(widget.get("source_id")) if widget.get("source_id") is not None else None,
                    widget.get("sql"),
                    _json_dumps(widget.get("sql_parameters") or []),
                    widget.get("dialect"),
                    _json_dumps(widget.get("visualization") or {}),
                    _json_dumps(cfg),
                    _json_dumps(widget.get("layout") or {}),
                    _json_dumps(widget.get("drilldown") or {}),
                    widget.get("result_id"),
                    str(widget.get("status") or "ready"),
                    widget.get("error"),
                    now,
                ),
            )

    def link_message(self, dashboard_id: str, user_id: int, chat_id: int, message_id: int) -> None:
        self.authorize(dashboard_id, user_id, required_role="editor")
        with self._connect() as conn:
            conn.execute(
                "UPDATE dashboards SET chat_id = ?, message_id = ?, updated_at = ? WHERE id = ?",
                (int(chat_id), int(message_id), _utc_now_iso(), str(dashboard_id)),
            )

    def get_dashboard(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        version: int | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        role = self.authorize(dashboard_id, user_id, required_role="viewer", tenant_id=tenant_id)
        with self._connect() as conn:
            dash = conn.execute(
                "SELECT * FROM dashboards WHERE id = ? AND deleted_at IS NULL",
                (str(dashboard_id),),
            ).fetchone()
            if dash is None:
                raise DashboardNotFoundError("Dashboard not found.")
            target_version = int(version or dash["active_version"])
            ver = conn.execute(
                "SELECT * FROM dashboard_versions WHERE dashboard_id = ? AND version_number = ?",
                (str(dashboard_id), target_version),
            ).fetchone()
            if ver is None:
                raise DashboardNotFoundError("Dashboard version not found.")
            widget_rows = conn.execute(
                "SELECT * FROM dashboard_widgets WHERE dashboard_id = ? AND version_number = ? ORDER BY updated_at ASC, widget_key ASC",
                (str(dashboard_id), target_version),
            ).fetchall()
            refreshes = conn.execute(
                "SELECT status, widgets_succeeded, widgets_failed, duration_ms, created_at "
                "FROM dashboard_refresh_history WHERE dashboard_id = ? ORDER BY id DESC LIMIT 5",
                (str(dashboard_id),),
            ).fetchall()

        widgets = []
        for w in widget_rows:
            cfg = _json_loads(w["config_json"], {})
            persisted_sem = cfg.get("source_column_semantics") if isinstance(cfg, dict) and isinstance(cfg.get("source_column_semantics"), dict) else {}
            widgets.append({
                "id": w["widget_key"],
                "widget_key": w["widget_key"],
                "widget_type": w["widget_type"],
                "title": w["title"],
                "question": w["question"],
                "source_id": w["source_id"],
                "sql": w["sql_text"],
                "sql_parameters": _json_loads(w["sql_parameters_json"], []),
                "dialect": w["dialect"],
                "visualization": _json_loads(w["visualization_json"], {}),
                "config": cfg,
                "column_semantics": persisted_sem,
                "layout": _json_loads(w["layout_json"], {}),
                "drilldown": _json_loads(w["drilldown_json"], {}),
                "result_id": w["last_result_id"],
                "status": w["last_status"],
                "error": w["last_error"],
                "updated_at": w["updated_at"],
            })

        return {
            "dashboard_id": dash["id"],
            "tenant_id": dash["tenant_id"],
            "owner_user_id": dash["owner_user_id"],
            "role": role,
            "chat_id": dash["chat_id"],
            "message_id": dash["message_id"],
            "title": dash["title"],
            "description": dash["description"],
            "source_ids": _json_loads(dash["source_ids_json"], []),
            "version": target_version,
            "active_version": dash["active_version"],
            "definition": _json_loads(ver["definition_json"], {}),
            "filters": _json_loads(ver["filters_json"], []),
            "layout": _json_loads(ver["layout_json"], []),
            "widgets": widgets,
            "refresh_history": [dict(r) for r in refreshes],
            "created_at": dash["created_at"],
            "updated_at": dash["updated_at"],
        }

    def list_dashboards(self, user_id: int, *, chat_id: int | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            params: list[Any] = [int(user_id), int(user_id)]
            chat_clause = ""
            if chat_id is not None:
                chat_clause = " AND d.chat_id = ?"
                params.append(int(chat_id))
            rows = conn.execute(
                f"""
                SELECT DISTINCT d.id, d.title, d.description, d.chat_id, d.message_id,
                       d.active_version, d.source_ids_json, d.created_at, d.updated_at,
                       CASE WHEN d.owner_user_id = ? THEN 'owner' ELSE p.role END AS role
                FROM dashboards d
                LEFT JOIN dashboard_permissions p
                  ON p.dashboard_id = d.id AND p.user_id = ?
                WHERE d.deleted_at IS NULL
                  AND (d.owner_user_id = ? OR p.user_id IS NOT NULL)
                  {chat_clause}
                ORDER BY d.updated_at DESC
                """,
                [int(user_id), int(user_id), int(user_id), *([int(chat_id)] if chat_id is not None else [])],
            ).fetchall()
        return [
            {
                "dashboard_id": r["id"],
                "title": r["title"],
                "description": r["description"],
                "chat_id": r["chat_id"],
                "message_id": r["message_id"],
                "version": r["active_version"],
                "source_ids": _json_loads(r["source_ids_json"], []),
                "role": r["role"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def get_latest_for_chat(self, chat_id: int, user_id: int) -> dict[str, Any] | None:
        items = self.list_dashboards(user_id, chat_id=chat_id)
        if not items:
            return None
        return self.get_dashboard(items[0]["dashboard_id"], user_id)

    def update_dashboard(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        title: str | None = None,
        description: str | None = None,
        definition: dict[str, Any] | None = None,
        widgets: list[dict[str, Any]] | None = None,
        filters: list[dict[str, Any]] | None = None,
        layout: list[dict[str, Any]] | None = None,
        change_summary: str = "Updated dashboard",
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new versioned snapshot of an existing dashboard."""
        self.authorize(dashboard_id, user_id, required_role="editor", tenant_id=tenant_id)
        current = self.get_dashboard(dashboard_id, user_id, tenant_id=tenant_id)
        next_version = int(current["active_version"]) + 1
        now = _utc_now_iso()
        next_title = str(title if title is not None else current["title"])[:180]
        next_description = str(description if description is not None else current["description"])[:1000]
        next_definition = definition if definition is not None else current["definition"]
        next_filters = filters if filters is not None else current["filters"]
        next_widgets = widgets if widgets is not None else current["widgets"]
        next_layout = layout if layout is not None else [
            {"id": w.get("widget_key") or w.get("id"), **(w.get("layout") or {})}
            for w in next_widgets
        ]

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE dashboards
                SET title = ?, description = ?, active_version = ?, updated_at = ?
                WHERE id = ?
                """,
                (next_title, next_description, next_version, now, str(dashboard_id)),
            )
            conn.execute(
                """
                INSERT INTO dashboard_versions (
                    dashboard_id, version_number, definition_json, filters_json,
                    layout_json, change_summary, created_by_user_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(dashboard_id),
                    next_version,
                    _json_dumps(next_definition),
                    _json_dumps(next_filters),
                    _json_dumps(next_layout),
                    str(change_summary or "Updated dashboard")[:300],
                    int(user_id),
                    now,
                ),
            )
            self._insert_widgets(conn, str(dashboard_id), next_version, next_widgets, now)
        self.invalidate_filter_cache(dashboard_id)
        return self.get_dashboard(dashboard_id, user_id, tenant_id=tenant_id)

    def update_active_filters(self, dashboard_id: str, user_id: int, filters: list[dict[str, Any]]) -> None:
        """Persist current filter values on the active version without creating a new version snapshot."""
        self.authorize(dashboard_id, user_id, required_role="editor")
        now = _utc_now_iso()
        with self._connect() as conn:
            dash = conn.execute(
                "SELECT active_version FROM dashboards WHERE id = ? AND deleted_at IS NULL",
                (str(dashboard_id),),
            ).fetchone()
            if dash is None:
                return
            conn.execute(
                "UPDATE dashboard_versions SET filters_json = ? WHERE dashboard_id = ? AND version_number = ?",
                (_json_dumps(list(filters or [])), str(dashboard_id), int(dash["active_version"])),
            )
            conn.execute("UPDATE dashboards SET updated_at = ? WHERE id = ?", (now, str(dashboard_id)))

    # =========================================================
    # TENANT & USER-ISOLATED FILTER RESULT CACHE
    # =========================================================

    @staticmethod
    def build_filter_cache_key(
        *,
        tenant_id: str,
        user_id: int,
        source_id: str,
        dashboard_id: str,
        widget_key: str,
        version_number: int,
        sql_text: str,
        normalized_filters: list[dict[str, Any]],
    ) -> str:
        import hashlib
        payload = {
            "tenant_id": str(tenant_id),
            "user_id": int(user_id),
            "source_id": str(source_id),
            "dashboard_id": str(dashboard_id),
            "widget_key": str(widget_key),
            "version_number": int(version_number),
            "sql_hash": hashlib.sha256(str(sql_text or "").encode("utf-8")).hexdigest()[:24],
            "filters": normalized_filters,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode("utf-8")).hexdigest()

    def get_filter_cache(
        self,
        cache_key: str,
        *,
        tenant_id: str,
        user_id: int,
        dashboard_id: str,
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT result_id, meta_json, expires_at
                FROM dashboard_filter_cache
                WHERE cache_key = ? AND tenant_id = ? AND user_id = ? AND dashboard_id = ?
                """,
                (str(cache_key), str(tenant_id), int(user_id), str(dashboard_id)),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at"]) < now:
                conn.execute("DELETE FROM dashboard_filter_cache WHERE cache_key = ?", (str(cache_key),))
                return None
        meta = _json_loads(row["meta_json"], {})
        return {"result_id": row["result_id"], **(meta if isinstance(meta, dict) else {})}

    def set_filter_cache(
        self,
        cache_key: str,
        *,
        tenant_id: str,
        user_id: int,
        dashboard_id: str,
        widget_key: str,
        source_id: str,
        version_number: int,
        result_id: str,
        meta: dict[str, Any],
        ttl_seconds: int = 900,
    ) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_filter_cache (
                    cache_key, tenant_id, user_id, dashboard_id, widget_key,
                    source_id, version_number, result_id, meta_json, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    result_id = excluded.result_id,
                    meta_json = excluded.meta_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    str(cache_key),
                    str(tenant_id),
                    int(user_id),
                    str(dashboard_id),
                    str(widget_key),
                    str(source_id),
                    int(version_number),
                    str(result_id),
                    _json_dumps(meta),
                    now,
                    now + max(1, int(ttl_seconds)),
                ),
            )

    def invalidate_filter_cache(self, dashboard_id: str, *, widget_key: str | None = None) -> int:
        with self._connect() as conn:
            if widget_key:
                cur = conn.execute(
                    "DELETE FROM dashboard_filter_cache WHERE dashboard_id = ? AND widget_key = ?",
                    (str(dashboard_id), str(widget_key)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM dashboard_filter_cache WHERE dashboard_id = ?",
                    (str(dashboard_id),),
                )
            return int(cur.rowcount or 0)

    def update_widget_runtime_state(
        self,
        dashboard_id: str,
        user_id: int,
        widget_key: str,
        *,
        result_id: str | None,
        status: str,
        error: str | None = None,
        sql_text: str | None = None,
        sql_parameters: list[Any] | None = None,
    ) -> None:
        self.authorize(dashboard_id, user_id, required_role="viewer")
        with self._connect() as conn:
            dash = conn.execute(
                "SELECT active_version FROM dashboards WHERE id = ? AND deleted_at IS NULL",
                (str(dashboard_id),),
            ).fetchone()
            if dash is None:
                return
            ver = int(dash["active_version"])
            if sql_text is not None:
                conn.execute(
                    """
                    UPDATE dashboard_widgets
                    SET last_result_id = ?, last_status = ?, last_error = ?,
                        sql_text = ?, sql_parameters_json = ?, updated_at = ?
                    WHERE dashboard_id = ? AND version_number = ? AND widget_key = ?
                    """,
                    (
                        result_id,
                        status,
                        error,
                        sql_text,
                        _json_dumps(sql_parameters or []),
                        _utc_now_iso(),
                        str(dashboard_id),
                        ver,
                        str(widget_key),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE dashboard_widgets
                    SET last_result_id = ?, last_status = ?, last_error = ?, updated_at = ?
                    WHERE dashboard_id = ? AND version_number = ? AND widget_key = ?
                    """,
                    (
                        result_id,
                        status,
                        error,
                        _utc_now_iso(),
                        str(dashboard_id),
                        ver,
                        str(widget_key),
                    ),
                )

    def record_refresh(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        widget_id: str | None = None,
        status: str = "completed",
        widgets_succeeded: int = 0,
        widgets_failed: int = 0,
        duration_ms: int = 0,
    ) -> None:
        self.authorize(dashboard_id, user_id, required_role="viewer")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_refresh_history (
                    dashboard_id, widget_id, triggered_by_user_id, status,
                    widgets_succeeded, widgets_failed, duration_ms, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(dashboard_id),
                    widget_id,
                    int(user_id),
                    status,
                    int(widgets_succeeded),
                    int(widgets_failed),
                    int(duration_ms),
                    _utc_now_iso(),
                ),
            )

    def list_versions(self, dashboard_id: str, user_id: int) -> list[dict[str, Any]]:
        self.authorize(dashboard_id, user_id, required_role="viewer")
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT version_number, change_summary, created_by_user_id, created_at
                FROM dashboard_versions
                WHERE dashboard_id = ?
                ORDER BY version_number DESC
                """,
                (str(dashboard_id),),
            ).fetchall()
        return [dict(r) for r in rows]

    def restore_version(self, dashboard_id: str, user_id: int, version_number: int) -> dict[str, Any]:
        self.authorize(dashboard_id, user_id, required_role="editor")
        old = self.get_dashboard(dashboard_id, user_id, version=version_number)
        return self.update_dashboard(
            dashboard_id,
            user_id,
            title=old["title"],
            description=old["description"],
            definition=old["definition"],
            widgets=old["widgets"],
            filters=old["filters"],
            layout=old["layout"],
            change_summary=f"Restored version {version_number}",
        )

    def delete_dashboard(self, dashboard_id: str, user_id: int) -> dict[str, Any]:
        """Permanently delete a dashboard and all dashboard-owned dependent records in one transaction.

        Strictly owner-authorized. Never affects shared resources (datasources,
        chat history, query history, result snapshots, profile caches, or other dashboards).
        """
        dash_id = str(dashboard_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT owner_user_id, deleted_at FROM dashboards WHERE id = ?",
                (dash_id,),
            ).fetchone()
            if row is None or row["deleted_at"] is not None:
                raise DashboardNotFoundError("Dashboard not found.")
            if int(row["owner_user_id"]) != int(user_id):
                raise DashboardAccessError("Only the dashboard owner can delete this dashboard.")

            # Delete dashboard-owned child records first to satisfy foreign-key constraints cleanly.
            dependent_tables = (
                "dashboard_filter_cache",
                "dashboard_intelligence_cache",
                "dashboard_intelligence_dismissals",
                "dashboard_refresh_history",
                "dashboard_user_preferences",
                "dashboard_permissions",
                "dashboard_widgets",
                "dashboard_versions",
            )
            deleted_counts: dict[str, int] = {}
            for tbl in dependent_tables:
                cur = conn.execute(f"DELETE FROM {tbl} WHERE dashboard_id = ?", (dash_id,))
                deleted_counts[tbl] = int(cur.rowcount or 0)

            cur = conn.execute(
                "DELETE FROM dashboards WHERE id = ? AND owner_user_id = ?",
                (dash_id, int(user_id)),
            )
            if int(cur.rowcount or 0) != 1:
                raise DashboardNotFoundError("Dashboard was already deleted.")
            deleted_counts["dashboards"] = 1
        return {"dashboard_id": dash_id, "deleted": True, "deleted_counts": deleted_counts}

    # =========================================================
    # OWNER-ISOLATED PROFILING CACHE
    # =========================================================

    @staticmethod
    def _profile_cache_key(owner_scope: str, source_key: str, table_name: str, structural_fingerprint: str) -> str:
        return f"{owner_scope}::{source_key}::{table_name}::{structural_fingerprint}"

    def get_cached_profile(
        self,
        owner_scope: str,
        source_key: str,
        table_name: str,
        structural_fingerprint: str,
    ) -> dict[str, Any] | None:
        key = self._profile_cache_key(owner_scope, source_key, table_name, structural_fingerprint)
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT profile_json, expires_at FROM dashboard_profile_cache
                WHERE cache_key = ? AND owner_scope = ?
                """,
                (key, str(owner_scope)),
            ).fetchone()
            if row is None:
                return None
            if float(row["expires_at"]) < now:
                conn.execute("DELETE FROM dashboard_profile_cache WHERE cache_key = ?", (key,))
                return None
        return _json_loads(row["profile_json"], None)

    def set_cached_profile(
        self,
        owner_scope: str,
        source_key: str,
        table_name: str,
        structural_fingerprint: str,
        profile: dict[str, Any],
        *,
        ttl_seconds: int = 1800,
    ) -> None:
        key = self._profile_cache_key(owner_scope, source_key, table_name, structural_fingerprint)
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_profile_cache (
                    cache_key, owner_scope, source_key, table_name,
                    structural_fingerprint, profile_json, computed_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    profile_json = excluded.profile_json,
                    computed_at = excluded.computed_at,
                    expires_at = excluded.expires_at
                """,
                (
                    key,
                    str(owner_scope),
                    str(source_key),
                    str(table_name),
                    str(structural_fingerprint),
                    _json_dumps(profile),
                    now,
                    now + max(1, int(ttl_seconds)),
                ),
            )

    def invalidate_profiles(self, owner_scope: str, source_key: str | None = None) -> int:
        with self._connect() as conn:
            if source_key is not None:
                cur = conn.execute(
                    "DELETE FROM dashboard_profile_cache WHERE owner_scope = ? AND source_key = ?",
                    (str(owner_scope), str(source_key)),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM dashboard_profile_cache WHERE owner_scope = ?",
                    (str(owner_scope),),
                )
            return int(cur.rowcount or 0)

    # =========================================================
    # USER-SCOPED DASHBOARD DISPLAY PREFERENCES (MULTI-CURRENCY)
    # =========================================================

    def get_user_currency_preference(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        tenant_id: str | None = None,
    ) -> dict[str, str | None]:
        """Return this user's persisted display currency & reporting rate date for a dashboard."""
        self.authorize(dashboard_id, user_id, required_role="viewer", tenant_id=tenant_id)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT display_currency, rate_date, updated_at
                FROM dashboard_user_preferences
                WHERE dashboard_id = ? AND user_id = ?
                """,
                (str(dashboard_id), int(user_id)),
            ).fetchone()
            if row is None:
                return {"display_currency": None, "rate_date": None, "updated_at": None}
            return {
                "display_currency": row["display_currency"],
                "rate_date": row["rate_date"],
                "updated_at": row["updated_at"],
            }

    def set_user_currency_preference(
        self,
        dashboard_id: str,
        user_id: int,
        display_currency: str | None,
        *,
        rate_date: str | None = None,
        tenant_id: str | None = None,
    ) -> dict[str, str | None]:
        """Persist this user's display currency preference without affecting other users."""
        self.authorize(dashboard_id, user_id, required_role="viewer", tenant_id=tenant_id)
        now = _utc_now_iso()
        curr = str(display_currency).strip().upper() if display_currency else None
        rdate = str(rate_date).strip() if rate_date else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_user_preferences (dashboard_id, user_id, display_currency, rate_date, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(dashboard_id, user_id) DO UPDATE SET
                    display_currency = excluded.display_currency,
                    rate_date = excluded.rate_date,
                    updated_at = excluded.updated_at
                """,
                (str(dashboard_id), int(user_id), curr, rdate, now),
            )
        return {"display_currency": curr, "rate_date": rdate, "updated_at": now}

    # =========================================================
    # USER-SCOPED SCHEMA ERD WORKSPACE LAYOUT PERSISTENCE
    # =========================================================

    def get_schema_layout(
        self,
        user_id: int,
        scope_key: str,
        *,
        tenant_id: str | None = None,
    ) -> dict[str, Any] | None:
        effective_tenant = str(tenant_id or f"user:{user_id}")
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT layout_json, updated_at
                FROM schema_workspace_layouts
                WHERE tenant_id = ? AND user_id = ? AND scope_key = ?
                """,
                (effective_tenant, int(user_id), str(scope_key)[:180]),
            ).fetchone()
            if row is None:
                return None
            payload = _json_loads(row["layout_json"], {})
            if not isinstance(payload, dict):
                return None
            return {**payload, "updated_at": row["updated_at"]}

    def save_schema_layout(
        self,
        user_id: int,
        scope_key: str,
        layout: dict[str, Any],
        *,
        tenant_id: str | None = None,
    ) -> dict[str, Any]:
        effective_tenant = str(tenant_id or f"user:{user_id}")
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schema_workspace_layouts (tenant_id, user_id, scope_key, layout_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(tenant_id, user_id, scope_key) DO UPDATE SET
                    layout_json = excluded.layout_json,
                    updated_at = excluded.updated_at
                """,
                (effective_tenant, int(user_id), str(scope_key)[:180], _json_dumps(layout), now),
            )
        return {**layout, "updated_at": now}

    # =========================================================
    # DASHBOARD INTELLIGENCE CACHE & RECOMMENDATION DISMISSALS
    # =========================================================

    def get_intelligence_cache(
        self,
        dashboard_id: str,
        user_id: int,
        *,
        cache_key: str | None = None,
    ) -> dict[str, Any] | None:
        with self._connect() as conn:
            if cache_key:
                row = conn.execute(
                    """
                    SELECT cache_key, algorithm_version, payload_json, stale, generated_at, expires_at
                    FROM dashboard_intelligence_cache
                    WHERE dashboard_id = ? AND user_id = ? AND cache_key = ?
                    """,
                    (str(dashboard_id), int(user_id), str(cache_key)),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT cache_key, algorithm_version, payload_json, stale, generated_at, expires_at
                    FROM dashboard_intelligence_cache
                    WHERE dashboard_id = ? AND user_id = ?
                    ORDER BY generated_at DESC
                    LIMIT 1
                    """,
                    (str(dashboard_id), int(user_id)),
                ).fetchone()
            if row is None:
                return None
            payload = _json_loads(row["payload_json"], None)
            if not isinstance(payload, dict):
                return None
            return {
                "cache_key": str(row["cache_key"]),
                "algorithm_version": str(row["algorithm_version"]),
                "payload": payload,
                "stale": bool(row["stale"]),
                "generated_at": str(row["generated_at"]),
                "expired": time.time() > float(row["expires_at"] or 0.0),
            }

    def save_intelligence_cache(
        self,
        dashboard_id: str,
        user_id: int,
        cache_key: str,
        payload: dict[str, Any],
        *,
        ttl_seconds: int = 900,
    ) -> None:
        now = _utc_now_iso()
        expires_at = time.time() + max(30, int(ttl_seconds))
        algo = str(payload.get("algorithm_version") or "1.0.0")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_intelligence_cache
                    (dashboard_id, user_id, cache_key, algorithm_version, payload_json, stale, generated_at, expires_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(dashboard_id, user_id, cache_key) DO UPDATE SET
                    algorithm_version = excluded.algorithm_version,
                    payload_json = excluded.payload_json,
                    stale = 0,
                    generated_at = excluded.generated_at,
                    expires_at = excluded.expires_at
                """,
                (str(dashboard_id), int(user_id), str(cache_key), algo, _json_dumps(payload), now, expires_at),
            )

    def invalidate_intelligence_cache(self, dashboard_id: str, user_id: int | None = None) -> None:
        with self._connect() as conn:
            if user_id is not None:
                conn.execute(
                    "UPDATE dashboard_intelligence_cache SET stale = 1 WHERE dashboard_id = ? AND user_id = ?",
                    (str(dashboard_id), int(user_id)),
                )
            else:
                conn.execute(
                    "UPDATE dashboard_intelligence_cache SET stale = 1 WHERE dashboard_id = ?",
                    (str(dashboard_id),),
                )

    def dismiss_recommendation(self, dashboard_id: str, user_id: int, recommendation_id: str) -> None:
        self.authorize(dashboard_id, user_id, required_role="viewer")
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO dashboard_intelligence_dismissals (dashboard_id, user_id, recommendation_id, dismissed_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(dashboard_id, user_id, recommendation_id) DO UPDATE SET
                    dismissed_at = excluded.dismissed_at
                """,
                (str(dashboard_id), int(user_id), str(recommendation_id)[:180], now),
            )

    def get_dismissed_recommendations(self, dashboard_id: str, user_id: int) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT recommendation_id
                FROM dashboard_intelligence_dismissals
                WHERE dashboard_id = ? AND user_id = ?
                """,
                (str(dashboard_id), int(user_id)),
            ).fetchall()
            return [str(r["recommendation_id"]) for r in rows]
