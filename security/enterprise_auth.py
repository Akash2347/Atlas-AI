"""Enterprise Identity, Configurable Tier RBAC+ABAC Policy Engine, and Database Registry."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from config import ATLAS_ENFORCE_DB_REGISTRY, DB_PATH, get_admin_emails, is_bootstrap_admin_email
from db.engine import DBIntegrityError, connect as db_connect, db_system_context, ensure_schema
from security.endpoint_guard import EndpointSecurityError, compute_canonical_db_id, validate_database_endpoint

# Granular permission actions (separated business data access vs technical administration)
DATA_ACTIONS: frozenset[str] = frozenset({
    "discover_database",
    "connect_database",
    "read_schema",
    "read_file",
    "execute_query",
    "export_results",
    "dashboard_refresh",
    "manage_connection",
})
ADMIN_ACTIONS: frozenset[str] = frozenset({
    "register_database",
    "manage_org_policies",
    "administer_platform",
    "approve_org_knowledge",
})
ALL_ACTIONS: frozenset[str] = DATA_ACTIONS | ADMIN_ACTIONS

# Supported UI operations mapped cleanly to enforceable backend actions
DATABASE_OPERATIONS: tuple[str, ...] = ("Read", "AI Query", "Export", "Dashboard Refresh")
FILE_OPERATIONS: tuple[str, ...] = ("Read", "AI Query", "Export", "Dashboard Refresh")

OP_TO_DB_ACTIONS: dict[str, tuple[str, ...]] = {
    "Read": ("discover_database", "connect_database", "read_schema"),
    "AI Query": ("execute_query",),
    "Export": ("export_results",),
    "Dashboard Refresh": ("dashboard_refresh",),
}

OP_TO_FILE_ACTIONS: dict[str, tuple[str, ...]] = {
    "Read": ("read_file",),
    "AI Query": ("execute_query",),
    "Export": ("export_results",),
    "Dashboard Refresh": ("dashboard_refresh",),
}

DIALECT_LABELS: dict[str, str] = {
    "postgresql": "PostgreSQL",
    "postgres": "PostgreSQL",
    "mssql": "Microsoft SQL Server",
    "sqlserver": "Microsoft SQL Server",
    "mysql": "MySQL",
    "sqlite": "SQLite",
}


def format_employee_id(user_id: int) -> str:
    return f"EMP-{int(user_id):04d}"


def parse_employee_id_query(query: str) -> int | None:
    cleaned = (query or "").strip().upper()
    if cleaned.startswith("EMP-"):
        cleaned = cleaned[4:].strip()
    elif cleaned.startswith("EMP"):
        cleaned = cleaned[3:].strip()
    if cleaned.isdigit():
        return int(cleaned)
    return None

GENERIC_DB_PERMISSION_DENIED = "You don't have permission to connect to this database."
GENERIC_ACTION_DENIED = "You don't have permission to perform this action."
GENERIC_ADMIN_DENIED = "Administrative permission is required for this operation."


class DatabaseAuthorizationError(PermissionError):
    """Raised when an employee lacks authorization to access or connect to a database."""

    def __init__(self, message: str = GENERIC_DB_PERMISSION_DENIED):
        super().__init__(message)


class AdminAuthorizationError(PermissionError):
    """Raised when a caller lacks technical/organizational administrative permission."""

    def __init__(self, message: str = GENERIC_ADMIN_DENIED):
        super().__init__(message)


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    reason: str
    org_id: str | None = None
    registry_id: str | None = None
    canonical_db_id: str | None = None
    verified_identity: bool = False
    restrictions: dict[str, Any] = field(default_factory=dict)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except (ValueError, TypeError):
        return default


DEFAULT_ORG_ID = "org_default"


class EnterpriseAuthService:
    """Data-driven multi-organization RBAC + ABAC authorization service.

    - Zero hardcoded organizations, employee tiers, classifications, or databases.
    - Separates technical administration (`is_platform_admin`, `is_org_admin`) from
      business data access tiers (`org_tiers.rank`).
    - Evaluates explicit deny overrides, explicit allow grants, configurable tier
      hierarchy, and table/column restrictions dynamically on every request.
    """

    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        ensure_schema(self.db_path)

    def _connect(self):
        return db_connect(self.db_path)

    # ------------------------------------------------------------------
    # Audit Helper
    # ------------------------------------------------------------------
    def record_audit(
        self,
        user_id: int | None,
        event_type: str,
        outcome: str,
        *,
        datasource_id: str = "",
        document_id: str = "",
        target_user_id: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        safe_details = {
            str(k): v
            for k, v in (details or {}).items()
            if not any(s in str(k).lower() for s in ("password", "secret", "token", "dsn", "credential"))
        }
        resolved_target: int | None = target_user_id
        if resolved_target is None:
            raw_t = safe_details.get("target_user_id")
            if raw_t is None and safe_details.get("subject_type") == "user":
                raw_t = safe_details.get("subject_id")
            if raw_t is not None and str(raw_t).strip().isdigit():
                resolved_target = int(str(raw_t).strip())
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO security_audit_log
                    (user_id, target_user_id, event_type, datasource_id, document_id, outcome, details_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(user_id) if user_id is not None else None,
                        int(resolved_target) if resolved_target is not None else None,
                        str(event_type),
                        str(datasource_id or ""),
                        str(document_id or ""),
                        str(outcome),
                        json.dumps(safe_details, default=str),
                        _now_iso(),
                    ),
                )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Organizations, Departments, Configurable Tiers & Employee Profiles
    # ------------------------------------------------------------------
    def ensure_default_organization(self, *, backfill_orphans: bool = True) -> dict[str, Any]:
        """Idempotently ensure a default organization exists and backfill legacy org_id=NULL records.

        - Preserves existing user/connection/document data without destroying snapshots.
        - Sets `enforce_registry=0` on the default org so single-workspace deployments remain
          backward-compatible while enabling organization-scoped immutable schema snapshot reuse.
        - Explicit enterprise organizations created via `create_organization()` remain completely isolated.
        """
        now = _now_iso()
        from db.engine import connect_admin, is_postgres as _is_pg
        from sqlalchemy.exc import ProgrammingError as _SAProgErr

        # On PostgreSQL runtime calls (backfill_orphans=False), never invoke establish_system_context().
        if _is_pg(self.db_path) and not backfill_orphans:
            existing_org = self.get_organization(DEFAULT_ORG_ID)
            if existing_org is not None:
                return existing_org
            return {
                "id": DEFAULT_ORG_ID,
                "name": "Default Workspace",
                "slug": "default-workspace",
                "enforce_registry": False,
                "settings": {},
            }

        try:
            ctx_mgr = connect_admin(self.db_path) if _is_pg(self.db_path) else self._connect()
            with db_system_context(), ctx_mgr as conn:
                row = conn.execute("SELECT * FROM organizations WHERE id = ?", (DEFAULT_ORG_ID,)).fetchone()
                if row is None:
                    try:
                        conn.execute(
                            """
                            INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at)
                            VALUES (?, ?, ?, 0, '{}', ?, ?)
                            """,
                            (DEFAULT_ORG_ID, "Default Workspace", "default-workspace", now, now),
                        )
                    except DBIntegrityError:
                        pass

                if backfill_orphans:
                    # 1. Assign legacy users with org_id IS NULL to default org
                    conn.execute(
                        "UPDATE users SET org_id = ? WHERE org_id IS NULL OR org_id = ''",
                        (DEFAULT_ORG_ID,),
                    )
                    # 2. Backfill database_connections org_id + canonical_db_id using owner's org_id
                    conns = conn.execute(
                        """
                        SELECT dc.id, dc.user_id, dc.org_id, dc.canonical_db_id, dc.dialect, dc.host,
                               dc.port, dc.database_name, dc.schema_name, u.org_id AS user_org_id
                        FROM database_connections dc
                        JOIN users u ON u.id = dc.user_id
                        """
                    ).fetchall()
                    for crow in conns:
                        eff_org = crow["org_id"] or crow["user_org_id"] or DEFAULT_ORG_ID
                        expected_cid, _ = compute_canonical_db_id(
                            eff_org,
                            crow["dialect"],
                            crow["host"],
                            int(crow["port"] or 0),
                            crow["database_name"],
                            crow["schema_name"] or "",
                        )
                        if crow["org_id"] != eff_org or crow["canonical_db_id"] != expected_cid:
                            conn.execute(
                                "UPDATE database_connections SET org_id = ?, canonical_db_id = ? WHERE id = ?",
                                (eff_org, expected_cid or None, crow["id"]),
                            )
                    # 3. Backfill datasource_documents org_id + canonical_db_id from their connection
                    docs = conn.execute(
                        """
                        SELECT d.id, d.org_id, d.canonical_db_id, dc.org_id AS conn_org_id, dc.canonical_db_id AS conn_cid
                        FROM datasource_documents d
                        JOIN database_connections dc ON dc.id = d.datasource_id AND dc.user_id = d.user_id
                        WHERE d.org_id IS NULL OR d.org_id = '' OR d.canonical_db_id IS NULL OR d.canonical_db_id = ''
                        """
                    ).fetchall()
                    for drow in docs:
                        eff_org = drow["org_id"] or drow["conn_org_id"] or DEFAULT_ORG_ID
                        eff_cid = drow["canonical_db_id"] or drow["conn_cid"]
                        conn.execute(
                            "UPDATE datasource_documents SET org_id = ?, canonical_db_id = ? WHERE id = ?",
                            (eff_org, eff_cid, drow["id"]),
                        )

                final_row = conn.execute("SELECT * FROM organizations WHERE id = ?", (DEFAULT_ORG_ID,)).fetchone()
                if final_row is not None:
                    return dict(final_row)
        except _SAProgErr:
            # Restricted runtime role (`atlas_runtime`) without ADMIN_DATABASE_URL cannot invoke
            # establish_system_context(); org_default is already seeded by migrations & register_user().
            pass

        return self.get_organization(DEFAULT_ORG_ID) or {
            "id": DEFAULT_ORG_ID,
            "name": "Default Workspace",
            "slug": "default-workspace",
            "enforce_registry": False,
            "settings": {},
        }

    def create_organization(
        self,
        name: str,
        slug: str,
        *,
        enforce_registry: bool = True,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()
        clean_slug = (slug or "").strip().lower()
        if not clean_name or not clean_slug:
            raise ValueError("Organization name and slug are required.")
        org_id = f"org_{uuid4().hex[:16]}"
        now = _now_iso()
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (org_id, clean_name, clean_slug, 1 if enforce_registry else 0, json.dumps(settings or {}), now, now),
                )
        except DBIntegrityError as exc:
            raise ValueError("An organization with this slug already exists.") from exc
        return {
            "id": org_id,
            "name": clean_name,
            "slug": clean_slug,
            "enforce_registry": bool(enforce_registry),
            "settings": settings or {},
        }

    def get_organization(self, org_id: str) -> dict[str, Any] | None:
        if not org_id:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM organizations WHERE id = ?", (str(org_id),)).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "enforce_registry": bool(row["enforce_registry"]),
            "settings": _parse_json(row["settings_json"], {}),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_department(self, org_id: str, name: str, *, description: str = "") -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not org_id or not clean_name:
            raise ValueError("Organization ID and department name are required.")
        dept_id = f"dept_{uuid4().hex[:16]}"
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO org_departments (id, org_id, name, description, created_at) VALUES (?, ?, ?, ?, ?)",
                (dept_id, str(org_id), clean_name, (description or "").strip(), now),
            )
        return {"id": dept_id, "org_id": str(org_id), "name": clean_name, "description": (description or "").strip()}

    def create_tier(self, org_id: str, name: str, rank: int, *, description: str = "") -> dict[str, Any]:
        clean_name = (name or "").strip()
        if not org_id or not clean_name:
            raise ValueError("Organization ID and tier name are required.")
        tier_id = f"tier_{uuid4().hex[:16]}"
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO org_tiers (id, org_id, name, rank, description, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (tier_id, str(org_id), clean_name, int(rank), (description or "").strip(), now),
            )
        return {
            "id": tier_id,
            "org_id": str(org_id),
            "name": clean_name,
            "rank": int(rank),
            "description": (description or "").strip(),
        }

    def assign_employee_profile(
        self,
        user_id: int,
        *,
        org_id: str | None = None,
        department_id: str | None = None,
        tier_id: str | None = None,
        role: str | None = None,
        is_org_admin: bool | None = None,
        is_platform_admin: bool | None = None,
        clear_revocation: bool = False,
    ) -> dict[str, Any]:
        updates: list[str] = []
        params: list[Any] = []
        if org_id is not None:
            updates.append("org_id = ?")
            params.append(str(org_id) if org_id else None)
        if department_id is not None:
            updates.append("department_id = ?")
            params.append(str(department_id) if department_id else None)
        if tier_id is not None:
            updates.append("tier_id = ?")
            params.append(str(tier_id) if tier_id else None)
        if role is not None:
            updates.append("role = ?")
            params.append(str(role).strip() or "analyst")
        if is_org_admin is not None:
            updates.append("is_org_admin = ?")
            params.append(1 if is_org_admin else 0)
        if is_platform_admin is not None:
            updates.append("is_platform_admin = ?")
            params.append(1 if is_platform_admin else 0)
        if clear_revocation:
            updates.append("access_revoked_at = NULL")
        if updates:
            params.append(int(user_id))
            with self._connect() as conn:
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(params))
        profile = self.get_employee_profile(user_id)
        if profile is None:
            raise ValueError("Employee not found.")
        return profile

    def revoke_employee_access(self, user_id: int, *, actor_user_id: int | None = None) -> None:
        now = _now_iso()
        with self._connect() as conn:
            conn.execute("UPDATE users SET access_revoked_at = ? WHERE id = ?", (now, int(user_id)))
        self.record_audit(
            actor_user_id, "employee_access_revoked", "revoked",
            details={"target_user_id": int(user_id)},
        )

    def sync_bootstrap_admin_emails(self, emails: list[str] | tuple[str, ...] | set[str] | frozenset[str] | None = None) -> int:
        """Sync ATLAS_ADMIN_EMAILS into PostgreSQL atlas_security.bootstrap_admin_emails via atlas_admin.

        Never uses atlas_runtime or weakens RLS; no-op on SQLite where env is evaluated directly.
        """
        from db.engine import connect_admin, is_postgres as _is_pg

        normalized = sorted({str(e).strip().lower() for e in (get_admin_emails() if emails is None else emails) if str(e).strip()})
        if not _is_pg(self.db_path):
            return len(normalized)
        with connect_admin(self.db_path) as conn:
            row = conn.execute(
                "SELECT atlas_security.sync_bootstrap_admin_emails(?)",
                (normalized,),
            ).fetchone()
        return int(row[0]) if row else len(normalized)

    def get_employee_profile(self, user_id: int) -> dict[str, Any] | None:
        # Uses caller's verified user/admin RLS context (never db_system_context() on runtime paths).
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT u.id, u.name, u.email, u.role, u.org_id, u.department_id, u.tier_id,
                       u.is_platform_admin, u.is_org_admin, u.access_revoked_at,
                       t.name AS tier_name, t.rank AS tier_rank,
                       d.name AS department_name,
                       o.name AS org_name, o.enforce_registry AS org_enforce_registry
                FROM users u
                LEFT JOIN org_tiers t ON t.id = u.tier_id
                LEFT JOIN org_departments d ON d.id = u.department_id
                LEFT JOIN organizations o ON o.id = u.org_id
                WHERE u.id = ?
                """,
                (int(user_id),),
            ).fetchone()
        if not row:
            return None
        is_platform = bool(row["is_platform_admin"])
        is_org = bool(row["is_org_admin"]) or is_bootstrap_admin_email(row["email"])
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "email": row["email"],
            "role": row["role"] or "analyst",
            "org_id": row["org_id"],
            "org_name": row["org_name"],
            "org_enforce_registry": bool(row["org_enforce_registry"]) if row["org_enforce_registry"] is not None else False,
            "department_id": row["department_id"],
            "department_name": row["department_name"],
            "tier_id": row["tier_id"],
            "tier_name": row["tier_name"],
            "tier_rank": int(row["tier_rank"]) if row["tier_rank"] is not None else None,
            "is_platform_admin": is_platform,
            "is_org_admin": is_org,
            "access_revoked_at": row["access_revoked_at"],
        }

    # ------------------------------------------------------------------
    # Administrator-Managed Approved Database Registry
    # ------------------------------------------------------------------
    def require_admin(self, user_id: int, action: str, *, org_id: str | None = None) -> dict[str, Any]:
        """Strictly separate technical/org administration from business data tiers."""
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"]:
            self.record_audit(user_id, f"admin:{action}", "denied_revoked")
            raise AdminAuthorizationError()
        if action == "administer_platform":
            if not profile["is_platform_admin"]:
                self.record_audit(user_id, f"admin:{action}", "denied_not_platform_admin")
                raise AdminAuthorizationError()
            return profile
        # Org-scoped admin actions require platform admin OR org admin of the SAME organization.
        # Crucially, a high-tier executive (e.g. Tier 4 CEO) with is_org_admin=False is DENIED.
        if profile["is_platform_admin"]:
            return profile
        if profile["is_org_admin"] and (org_id is None or profile["org_id"] == str(org_id)):
            return profile
        self.record_audit(
            user_id, f"admin:{action}", "denied_not_admin",
            details={"requested_org_id": org_id, "user_org_id": profile["org_id"], "tier_rank": profile["tier_rank"]},
        )
        raise AdminAuthorizationError()

    def register_database(
        self,
        *,
        org_id: str,
        name: str,
        classification: str,
        dialect: str,
        host: str,
        port: int,
        database_name: str,
        schema_name: str = "",
        min_tier_rank: int | None = None,
        access_policy: dict[str, Any] | None = None,
        registered_by_user_id: int | None = None,
        enforce_admin_check: bool = True,
        allow_private_endpoints: bool | None = None,
    ) -> dict[str, Any]:
        if enforce_admin_check and registered_by_user_id is not None:
            self.require_admin(registered_by_user_id, "register_database", org_id=org_id)

        endpoint = validate_database_endpoint(
            dialect, host, port, database_name,
            allow_private_endpoints=allow_private_endpoints,
            resolve_dns=False,
        )
        canonical_db_id, verified = compute_canonical_db_id(
            org_id, endpoint["dialect"], endpoint["host"], endpoint["port"], endpoint["database_name"], schema_name
        )
        if not verified:
            raise ValueError("Unable to establish a canonical database identity for registry entry.")

        reg_id = f"dbreg_{uuid4().hex[:16]}"
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approved_databases
                (id, org_id, name, classification, min_tier_rank, dialect, host, port,
                 database_name, schema_name, canonical_db_id, access_policy_json,
                 is_active, registered_by_user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    reg_id,
                    str(org_id),
                    (name or "").strip(),
                    (classification or "internal").strip().lower(),
                    int(min_tier_rank) if min_tier_rank is not None else None,
                    endpoint["dialect"],
                    endpoint["host"],
                    endpoint["port"],
                    endpoint["database_name"],
                    (schema_name or "").strip(),
                    canonical_db_id,
                    json.dumps(access_policy or {}),
                    int(registered_by_user_id) if registered_by_user_id is not None else None,
                    now,
                    now,
                ),
            )
        self.record_audit(
            registered_by_user_id, "database_registered", "success",
            datasource_id=reg_id,
            details={"org_id": org_id, "classification": classification, "canonical_db_id": canonical_db_id},
        )
        return self.get_registered_database(reg_id)  # type: ignore[return-value]

    def get_registered_database(self, registry_id: str) -> dict[str, Any] | None:
        if not registry_id:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM approved_databases WHERE id = ?", (str(registry_id),)).fetchone()
        return self._registry_dict(row) if row else None

    def find_registered_database(
        self,
        org_id: str,
        *,
        dialect: str,
        host: str,
        port: int,
        database_name: str,
        schema_name: str = "",
    ) -> dict[str, Any] | None:
        canonical_db_id, verified = compute_canonical_db_id(
            org_id, dialect, host, port, database_name, schema_name
        )
        if not verified:
            return None
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM approved_databases
                WHERE org_id = ? AND canonical_db_id = ? AND is_active = 1
                LIMIT 1
                """,
                (str(org_id), canonical_db_id),
            ).fetchone()
        return self._registry_dict(row) if row else None

    def deactivate_database(self, registry_id: str, *, actor_user_id: int | None = None) -> None:
        reg = self.get_registered_database(registry_id)
        if not reg:
            raise ValueError("Registered database not found.")
        if actor_user_id is not None:
            self.require_admin(actor_user_id, "register_database", org_id=reg["org_id"])
        with self._connect() as conn:
            conn.execute(
                "UPDATE approved_databases SET is_active = 0, updated_at = ? WHERE id = ?",
                (_now_iso(), str(registry_id)),
            )
        self.record_audit(actor_user_id, "database_deactivated", "success", datasource_id=registry_id)

    @staticmethod
    def _registry_dict(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "org_id": row["org_id"],
            "name": row["name"],
            "classification": row["classification"],
            "min_tier_rank": int(row["min_tier_rank"]) if row["min_tier_rank"] is not None else None,
            "dialect": row["dialect"],
            "host": row["host"],
            "port": int(row["port"]),
            "database_name": row["database_name"],
            "schema_name": row["schema_name"] or "",
            "canonical_db_id": row["canonical_db_id"],
            "access_policy": _parse_json(row["access_policy_json"], {}),
            "is_active": bool(row["is_active"]),
            "registered_by_user_id": row["registered_by_user_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # ------------------------------------------------------------------
    # Explicit RBAC/ABAC Grants & Revocation
    # ------------------------------------------------------------------
    def grant_database_access(
        self,
        *,
        org_id: str,
        registry_id: str,
        subject_type: str,
        subject_id: str,
        actions: list[str] | tuple[str, ...] | set[str],
        effect: str = "allow",
        restrictions: dict[str, Any] | None = None,
        granted_by_user_id: int | None = None,
        enforce_admin_check: bool = True,
    ) -> dict[str, Any]:
        if enforce_admin_check and granted_by_user_id is not None:
            self.require_admin(granted_by_user_id, "manage_org_policies", org_id=org_id)
        if subject_type not in {"user", "role", "department", "tier"}:
            raise ValueError("subject_type must be one of: user, role, department, tier.")
        if effect not in {"allow", "deny"}:
            raise ValueError("effect must be 'allow' or 'deny'.")
        clean_actions = sorted({str(a).strip() for a in actions if str(a).strip() in ALL_ACTIONS})
        if not clean_actions:
            raise ValueError("At least one valid permission action is required.")

        grant_id = f"grant_{uuid4().hex[:16]}"
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO database_access_grants
                (id, org_id, registry_id, subject_type, subject_id, actions_json,
                 effect, restrictions_json, granted_by_user_id, revoked_at, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    grant_id,
                    str(org_id),
                    str(registry_id),
                    subject_type,
                    str(subject_id),
                    json.dumps(clean_actions),
                    effect,
                    json.dumps(restrictions or {}),
                    int(granted_by_user_id) if granted_by_user_id is not None else None,
                    now,
                    now,
                ),
            )
        self.record_audit(
            granted_by_user_id, "database_grant_created", effect,
            datasource_id=registry_id,
            details={"grant_id": grant_id, "subject_type": subject_type, "subject_id": str(subject_id), "actions": clean_actions},
        )
        return {
            "id": grant_id,
            "org_id": str(org_id),
            "registry_id": str(registry_id),
            "subject_type": subject_type,
            "subject_id": str(subject_id),
            "actions": clean_actions,
            "effect": effect,
            "restrictions": restrictions or {},
        }

    def revoke_grant(self, grant_id: str, *, actor_user_id: int | None = None) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT org_id, registry_id FROM database_access_grants WHERE id = ?", (str(grant_id),)).fetchone()
            if not row:
                raise ValueError("Grant not found.")
            if actor_user_id is not None:
                self.require_admin(actor_user_id, "manage_org_policies", org_id=row["org_id"])
            conn.execute(
                "UPDATE database_access_grants SET revoked_at = ?, updated_at = ? WHERE id = ?",
                (_now_iso(), _now_iso(), str(grant_id)),
            )
        self.record_audit(actor_user_id, "database_grant_revoked", "revoked", datasource_id=row["registry_id"], details={"grant_id": grant_id})

    # ------------------------------------------------------------------
    # Policy Evaluation Engine (RBAC + ABAC)
    # ------------------------------------------------------------------
    def _matching_grants(self, profile: dict[str, Any], registry_id: str) -> list[dict[str, Any]]:
        subjects: list[tuple[str, str]] = [
            ("user", str(profile["id"])),
            ("role", str(profile["role"])),
        ]
        if profile.get("department_id"):
            subjects.append(("department", str(profile["department_id"])))
        if profile.get("tier_id"):
            subjects.append(("tier", str(profile["tier_id"])))

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM database_access_grants
                WHERE org_id = ? AND registry_id = ? AND revoked_at IS NULL
                """,
                (str(profile["org_id"]), str(registry_id)),
            ).fetchall()

        subject_set = set(subjects)
        matched = []
        for row in rows:
            if (row["subject_type"], str(row["subject_id"])) in subject_set:
                matched.append({
                    "id": row["id"],
                    "subject_type": row["subject_type"],
                    "subject_id": row["subject_id"],
                    "actions": set(_parse_json(row["actions_json"], [])),
                    "effect": row["effect"],
                    "restrictions": _parse_json(row["restrictions_json"], {}),
                })
        return matched

    @staticmethod
    def _merge_restrictions(grants: list[dict[str, Any]], policy: dict[str, Any]) -> dict[str, Any]:
        allowed_tables: set[str] | None = None
        denied_tables: set[str] = set()
        denied_columns: dict[str, set[str]] = {}

        sources = [policy] + [g["restrictions"] for g in grants if g["effect"] == "allow"]
        for src in sources:
            if not isinstance(src, dict):
                continue
            if isinstance(src.get("allowed_tables"), list) and src["allowed_tables"]:
                s = {str(t).lower() for t in src["allowed_tables"]}
                allowed_tables = s if allowed_tables is None else (allowed_tables & s)
            if isinstance(src.get("denied_tables"), list):
                denied_tables.update(str(t).lower() for t in src["denied_tables"])
            if isinstance(src.get("denied_columns"), dict):
                for tbl, cols in src["denied_columns"].items():
                    if isinstance(cols, list):
                        denied_columns.setdefault(str(tbl).lower(), set()).update(str(c).lower() for c in cols)

        out: dict[str, Any] = {}
        if allowed_tables is not None:
            out["allowed_tables"] = sorted(allowed_tables - denied_tables)
        if denied_tables:
            out["denied_tables"] = sorted(denied_tables)
        if denied_columns:
            out["denied_columns"] = {k: sorted(v) for k, v in sorted(denied_columns.items())}
        return out

    def authorize_registry_database(
        self,
        user_id: int,
        registry_id: str,
        action: str,
    ) -> AccessDecision:
        """Evaluate RBAC + ABAC policy for an employee against a registered database."""
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"]:
            return AccessDecision(False, "employee_revoked_or_missing")

        reg = self.get_registered_database(registry_id)
        if not reg or not reg["is_active"]:
            return AccessDecision(False, "registry_missing_or_inactive", org_id=profile["org_id"])

        # Strict organization boundary
        if not profile["org_id"] or str(profile["org_id"]) != str(reg["org_id"]):
            return AccessDecision(False, "cross_organization_denied", org_id=profile["org_id"])

        if action in ADMIN_ACTIONS:
            try:
                self.require_admin(user_id, action, org_id=reg["org_id"])
                return AccessDecision(
                    True, "admin_authorized",
                    org_id=reg["org_id"], registry_id=reg["id"],
                    canonical_db_id=reg["canonical_db_id"], verified_identity=True,
                )
            except AdminAuthorizationError:
                return AccessDecision(False, "admin_permission_denied", org_id=reg["org_id"])

        grants = self._matching_grants(profile, reg["id"])

        # 1. Explicit DENY always wins
        for g in grants:
            if g["effect"] == "deny" and action in g["actions"]:
                return AccessDecision(False, "explicit_deny_grant", org_id=reg["org_id"], registry_id=reg["id"])

        # 2. Explicit ALLOW grant
        def _grant_permits(g: dict[str, Any], act: str) -> bool:
            if act in g["actions"]:
                return True
            # Backward compatibility: legacy grants without strict_operations treat execute_query as permitting dashboard_refresh
            if act == "dashboard_refresh" and "execute_query" in g["actions"] and not (g.get("restrictions") or {}).get("strict_operations"):
                return True
            return False

        allow_grants = [g for g in grants if g["effect"] == "allow" and _grant_permits(g, action)]
        restrictions = self._merge_restrictions(grants, reg.get("access_policy") or {})
        if allow_grants:
            return AccessDecision(
                True, "explicit_allow_grant",
                org_id=reg["org_id"], registry_id=reg["id"],
                canonical_db_id=reg["canonical_db_id"], verified_identity=True,
                restrictions=restrictions,
            )
        # If the user has an explicit user-level allow grant with strict_operations=True for this DB
        # that does NOT include this action, do not fall through to org_open/tier defaults.
        for g in grants:
            if g["effect"] == "allow" and g["subject_type"] == "user" and (g.get("restrictions") or {}).get("strict_operations"):
                return AccessDecision(False, "action_not_permitted_by_grant", org_id=reg["org_id"], registry_id=reg["id"])

        # 3. Configurable tier hierarchy (data-driven via org_tiers.rank and approved_databases.min_tier_rank)
        policy = reg.get("access_policy") or {}
        allowed_depts = policy.get("allowed_department_ids")
        if isinstance(allowed_depts, list) and allowed_depts:
            if profile.get("department_id") not in allowed_depts:
                return AccessDecision(False, "department_policy_denied", org_id=reg["org_id"], registry_id=reg["id"])

        policy_actions = set(policy.get("default_actions") or DATA_ACTIONS)
        if action not in policy_actions:
            return AccessDecision(False, "action_not_permitted_by_policy", org_id=reg["org_id"], registry_id=reg["id"])

        min_rank = reg["min_tier_rank"]
        user_rank = profile["tier_rank"]
        # min_tier_rank is None or 0 => open to all active employees in the organization (e.g. shared customer DBs)
        if min_rank is None or min_rank <= 0:
            if user_rank is not None or profile["org_id"]:
                return AccessDecision(
                    True, "org_open_classification",
                    org_id=reg["org_id"], registry_id=reg["id"],
                    canonical_db_id=reg["canonical_db_id"], verified_identity=True,
                    restrictions=restrictions,
                )
        elif user_rank is not None and user_rank >= min_rank:
            return AccessDecision(
                True, "tier_hierarchy_allowed",
                org_id=reg["org_id"], registry_id=reg["id"],
                canonical_db_id=reg["canonical_db_id"], verified_identity=True,
                restrictions=restrictions,
            )

        return AccessDecision(False, "insufficient_tier_or_grants", org_id=reg["org_id"], registry_id=reg["id"])

    def list_visible_databases(self, user_id: int) -> list[dict[str, Any]]:
        """Return ONLY registered databases permitted for the authenticated employee."""
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"] or not profile["org_id"]:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM approved_databases WHERE org_id = ? AND is_active = 1 ORDER BY name ASC",
                (str(profile["org_id"]),),
            ).fetchall()
        visible = []
        for row in rows:
            reg = self._registry_dict(row)
            decision = self.authorize_registry_database(user_id, reg["id"], "discover_database")
            if decision.allowed:
                visible.append({
                    "id": reg["id"],
                    "name": reg["name"],
                    "classification": reg["classification"],
                    "dialect": reg["dialect"],
                    "host": reg["host"],
                    "port": reg["port"],
                    "database_name": reg["database_name"],
                    "schema_name": reg["schema_name"],
                    "canonical_db_id": reg["canonical_db_id"],
                })
        return visible

    def authorize_connection_submission(
        self,
        user_id: int,
        *,
        dialect: str,
        host: str,
        port: int,
        database_name: str,
        schema_name: str = "",
        allow_private_endpoints: bool | None = None,
    ) -> AccessDecision:
        """Authorize a database connection submission BEFORE validating or persisting credentials.

        Raises `DatabaseAuthorizationError("You don't have permission to connect to this database.")`
        on any unauthorized request so restricted databases are never revealed.
        """
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"]:
            self.record_audit(user_id, "connection_authorize", "denied_revoked")
            raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)

        # Always run SSRF / endpoint validation before touching credentials or connecting
        try:
            endpoint = validate_database_endpoint(
                dialect, host, port, database_name,
                allow_private_endpoints=allow_private_endpoints,
            )
        except EndpointSecurityError as exc:
            self.record_audit(
                user_id, "connection_authorize", "denied_endpoint_ssrf",
                details={"dialect": dialect, "reason": str(exc)},
            )
            raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED) from exc

        enforce = bool(profile["org_enforce_registry"] or ATLAS_ENFORCE_DB_REGISTRY)
        org_id = profile["org_id"]

        if enforce:
            if not org_id:
                self.record_audit(user_id, "connection_authorize", "denied_no_org")
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            reg = self.find_registered_database(
                org_id,
                dialect=endpoint["dialect"],
                host=endpoint["host"],
                port=endpoint["port"],
                database_name=endpoint["database_name"],
                schema_name=schema_name,
            )
            if not reg:
                self.record_audit(
                    user_id, "connection_authorize", "denied_unregistered_endpoint",
                    details={"org_id": org_id, "dialect": endpoint["dialect"]},
                )
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            decision = self.authorize_registry_database(user_id, reg["id"], "connect_database")
            if not decision.allowed:
                self.record_audit(
                    user_id, "connection_authorize", f"denied_{decision.reason}",
                    datasource_id=reg["id"], details={"org_id": org_id},
                )
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            self.record_audit(
                user_id, "connection_authorize", "allowed",
                datasource_id=reg["id"], details={"org_id": org_id, "reason": decision.reason},
            )
            return decision

        # Unenforced local/dev workspace mode: ensure user belongs to default org so canonical DB
        # identity is verified and organization-scoped snapshot reuse is active.
        if not org_id:
            default_org = self.ensure_default_organization(backfill_orphans=False)
            org_id = default_org["id"]
            with self._connect() as conn:
                conn.execute("UPDATE users SET org_id = ? WHERE id = ? AND (org_id IS NULL OR org_id = '')", (org_id, int(user_id)))
        canonical_id, verified = compute_canonical_db_id(
            org_id, endpoint["dialect"], endpoint["host"], endpoint["port"], endpoint["database_name"], schema_name
        )
        return AccessDecision(
            allowed=True,
            reason="local_workspace_allowed",
            org_id=org_id,
            registry_id=None,
            canonical_db_id=canonical_id or None,
            verified_identity=verified,
            restrictions={},
        )

    def authorize_datasource_action(
        self,
        user_id: int,
        connection_id: str,
        action: str,
    ) -> AccessDecision:
        """Revalidate live permissions for an existing saved datasource connection."""
        raw_conn_id = str(connection_id or "")
        if raw_conn_id.startswith("db:"):
            raw_conn_id = raw_conn_id[3:]
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"]:
            self.record_audit(user_id, f"datasource:{action}", "denied_revoked", datasource_id=raw_conn_id)
            raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)

        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, user_id, org_id, registry_id, canonical_db_id, dialect, host, port, database_name, schema_name "
                "FROM database_connections WHERE id = ? AND user_id = ?",
                (raw_conn_id, int(user_id)),
            ).fetchone()
        if not row:
            self.record_audit(user_id, f"datasource:{action}", "denied_not_owner", datasource_id=raw_conn_id)
            raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)

        registry_id = row["registry_id"]
        enforce = bool(profile["org_enforce_registry"] or ATLAS_ENFORCE_DB_REGISTRY)

        if registry_id:
            decision = self.authorize_registry_database(user_id, registry_id, action)
            if not decision.allowed:
                self.record_audit(
                    user_id, f"datasource:{action}", f"denied_{decision.reason}",
                    datasource_id=connection_id, details={"registry_id": registry_id},
                )
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            return decision

        if enforce:
            # Connection lacks a registry_id under an enforced org -> look up live registry entry
            if not profile["org_id"]:
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            reg = self.find_registered_database(
                profile["org_id"],
                dialect=row["dialect"],
                host=row["host"],
                port=int(row["port"]),
                database_name=row["database_name"],
                schema_name=row["schema_name"] or "",
            )
            if not reg:
                self.record_audit(user_id, f"datasource:{action}", "denied_unregistered", datasource_id=connection_id)
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            decision = self.authorize_registry_database(user_id, reg["id"], action)
            if not decision.allowed:
                self.record_audit(
                    user_id, f"datasource:{action}", f"denied_{decision.reason}",
                    datasource_id=connection_id, details={"registry_id": reg["id"]},
                )
                raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
            return decision

        eff_org = profile["org_id"]
        if not eff_org:
            default_org = self.ensure_default_organization(backfill_orphans=False)
            eff_org = default_org["id"]
            with self._connect() as conn:
                conn.execute(
                    "UPDATE users SET org_id = ? WHERE id = ? AND (org_id IS NULL OR org_id = '')",
                    (eff_org, int(user_id)),
                )
        canonical_id, verified = compute_canonical_db_id(
            eff_org, row["dialect"], row["host"], int(row["port"]), row["database_name"], row["schema_name"] or ""
        )
        if row["org_id"] != eff_org or row["canonical_db_id"] != (canonical_id or None):
            with self._connect() as conn:
                conn.execute(
                    "UPDATE database_connections SET org_id = ?, canonical_db_id = ? WHERE id = ? AND user_id = ?",
                    (eff_org, canonical_id or None, raw_conn_id, int(user_id)),
                )
        # Even in single-org default workspace mode, if an approved_databases entry exists for this
        # canonical DB, evaluate live RBAC/ABAC grants so admin revocations and scopes take effect immediately.
        if canonical_id:
            reg = self.find_registered_database(
                eff_org,
                dialect=row["dialect"],
                host=row["host"],
                port=int(row["port"]),
                database_name=row["database_name"],
                schema_name=row["schema_name"] or "",
            )
            if reg:
                decision = self.authorize_registry_database(user_id, reg["id"], action)
                if not decision.allowed:
                    self.record_audit(
                        user_id, f"datasource:{action}", f"denied_{decision.reason}",
                        datasource_id=connection_id, details={"registry_id": reg["id"]},
                    )
                    raise DatabaseAuthorizationError(GENERIC_DB_PERMISSION_DENIED)
                return decision
        return AccessDecision(
            allowed=True,
            reason="owner_local_allowed",
            org_id=eff_org,
            registry_id=None,
            canonical_db_id=canonical_id or None,
            verified_identity=verified,
            restrictions={},
        )

    # ------------------------------------------------------------------
    # Organizational File Registry & File Access Authorization
    # ------------------------------------------------------------------
    def register_file_resource(
        self,
        *,
        org_id: str,
        owner_user_id: int,
        filename: str,
        original_filename: str,
        file_ext: str,
        file_size: int = 0,
        file_hash: str = "",
        canonical_file_id: str = "",
        storage_relpath: str = "",
        sheets: list[str] | None = None,
        columns_by_sheet: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        ext = (file_ext or Path(filename).suffix).lower()
        res_type = "csv" if ext == ".csv" else "excel"
        now = _now_iso()
        clean_sheets = [str(s) for s in (sheets or []) if str(s).strip()]
        clean_cols = {
            str(k): [str(c) for c in (v or [])]
            for k, v in (columns_by_sheet or {}).items()
        }
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT id FROM org_file_resources
                WHERE org_id = ? AND owner_user_id = ? AND filename = ? AND is_active = 1
                LIMIT 1
                """,
                (str(org_id), int(owner_user_id), str(filename)),
            ).fetchone()
            if existing:
                file_id = existing["id"]
                conn.execute(
                    """
                    UPDATE org_file_resources
                    SET original_filename = ?, file_ext = ?, resource_type = ?, file_size = ?,
                        file_hash = ?, canonical_file_id = ?, storage_relpath = ?,
                        sheets_json = ?, columns_json = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(original_filename or filename),
                        ext,
                        res_type,
                        int(file_size),
                        str(file_hash or ""),
                        str(canonical_file_id or ""),
                        str(storage_relpath or ""),
                        json.dumps(clean_sheets),
                        json.dumps(clean_cols),
                        now,
                        file_id,
                    ),
                )
            else:
                file_id = f"filereg_{uuid4().hex[:16]}"
                conn.execute(
                    """
                    INSERT INTO org_file_resources
                    (id, org_id, owner_user_id, filename, original_filename, file_ext, resource_type,
                     file_size, file_hash, canonical_file_id, storage_relpath, sheets_json, columns_json,
                     is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        file_id,
                        str(org_id),
                        int(owner_user_id),
                        str(filename),
                        str(original_filename or filename),
                        ext,
                        res_type,
                        int(file_size),
                        str(file_hash or ""),
                        str(canonical_file_id or ""),
                        str(storage_relpath or ""),
                        json.dumps(clean_sheets),
                        json.dumps(clean_cols),
                        now,
                        now,
                    ),
                )
        return self.get_file_resource(file_id)  # type: ignore[return-value]

    def get_file_resource(self, file_resource_id: str) -> dict[str, Any] | None:
        if not file_resource_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM org_file_resources WHERE id = ?",
                (str(file_resource_id),),
            ).fetchone()
        return self._file_resource_dict(row) if row else None

    def find_file_resource_by_name(self, org_id: str, filename: str, owner_user_id: int | None = None) -> dict[str, Any] | None:
        if not filename:
            return None
        clean = str(filename)
        if clean.startswith("file:"):
            clean = clean[len("file:"):]
        with self._connect() as conn:
            if owner_user_id is not None:
                row = conn.execute(
                    """
                    SELECT * FROM org_file_resources
                    WHERE org_id = ? AND owner_user_id = ? AND filename = ? AND is_active = 1
                    LIMIT 1
                    """,
                    (str(org_id), int(owner_user_id), clean),
                ).fetchone()
                if row:
                    return self._file_resource_dict(row)
            row = conn.execute(
                """
                SELECT * FROM org_file_resources
                WHERE org_id = ? AND filename = ? AND is_active = 1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (str(org_id), clean),
            ).fetchone()
        return self._file_resource_dict(row) if row else None

    def deactivate_file_resource(self, owner_user_id: int, filename: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE org_file_resources
                SET is_active = 0, updated_at = ?
                WHERE owner_user_id = ? AND filename = ? AND is_active = 1
                """,
                (_now_iso(), int(owner_user_id), str(filename)),
            )

    @staticmethod
    def _file_resource_dict(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "org_id": row["org_id"],
            "owner_user_id": int(row["owner_user_id"]),
            "filename": row["filename"],
            "original_filename": row["original_filename"],
            "file_ext": row["file_ext"],
            "resource_type": row["resource_type"],
            "file_size": int(row["file_size"] or 0),
            "file_hash": row["file_hash"] or "",
            "canonical_file_id": row["canonical_file_id"] or "",
            "storage_relpath": row["storage_relpath"] or "",
            "sheets": _parse_json(row["sheets_json"], []),
            "columns_by_sheet": _parse_json(row["columns_json"], {}),
            "is_active": bool(row["is_active"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _matching_file_grants(self, profile: dict[str, Any], file_resource_id: str) -> list[dict[str, Any]]:
        subjects: list[tuple[str, str]] = [
            ("user", str(profile["id"])),
            ("role", str(profile["role"])),
        ]
        if profile.get("department_id"):
            subjects.append(("department", str(profile["department_id"])))
        if profile.get("tier_id"):
            subjects.append(("tier", str(profile["tier_id"])))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM file_access_grants
                WHERE org_id = ? AND file_resource_id = ? AND revoked_at IS NULL
                """,
                (str(profile["org_id"]), str(file_resource_id)),
            ).fetchall()
        subject_set = set(subjects)
        matched = []
        for row in rows:
            if (row["subject_type"], str(row["subject_id"])) in subject_set:
                matched.append({
                    "id": row["id"],
                    "subject_type": row["subject_type"],
                    "subject_id": row["subject_id"],
                    "actions": set(_parse_json(row["actions_json"], [])),
                    "effect": row["effect"],
                    "restrictions": _parse_json(row["restrictions_json"], {}),
                })
        return matched

    @staticmethod
    def _merge_file_restrictions(grants: list[dict[str, Any]]) -> dict[str, Any]:
        allowed_sheets: set[str] | None = None
        denied_columns: dict[str, set[str]] = {}
        flat_denied_cols: set[str] = set()
        for g in grants:
            if g["effect"] != "allow":
                continue
            r = g.get("restrictions") or {}
            if isinstance(r.get("allowed_sheets"), list) and r["allowed_sheets"]:
                s = {str(x) for x in r["allowed_sheets"]}
                allowed_sheets = s if allowed_sheets is None else (allowed_sheets & s)
            if isinstance(r.get("denied_columns"), dict):
                for sheet, cols in r["denied_columns"].items():
                    if isinstance(cols, list):
                        denied_columns.setdefault(str(sheet).lower(), set()).update(str(c).lower() for c in cols)
            elif isinstance(r.get("denied_columns"), list):
                flat_denied_cols.update(str(c).lower() for c in r["denied_columns"])
        out: dict[str, Any] = {}
        if allowed_sheets is not None:
            out["allowed_sheets"] = sorted(allowed_sheets)
        if denied_columns:
            out["denied_columns"] = {k: sorted(v) for k, v in sorted(denied_columns.items())}
        if flat_denied_cols:
            out["denied_columns_flat"] = sorted(flat_denied_cols)
        return out

    def authorize_file_resource(
        self,
        user_id: int,
        file_resource_or_name: str,
        action: str,
        *,
        raise_on_deny: bool = False,
    ) -> AccessDecision:
        """Evaluate RBAC/ABAC policy for an employee against an organizational Excel/CSV file."""
        profile = self.get_employee_profile(user_id)
        if not profile or profile["access_revoked_at"]:
            self.record_audit(user_id, f"file:{action}", "denied_revoked", datasource_id=str(file_resource_or_name))
            if raise_on_deny:
                raise DatabaseAuthorizationError("You don't have permission to access this file.")
            return AccessDecision(False, "employee_revoked_or_missing")

        org_id = profile["org_id"] or DEFAULT_ORG_ID
        fres = self.get_file_resource(file_resource_or_name)
        if fres is None:
            fres = self.find_file_resource_by_name(org_id, file_resource_or_name, owner_user_id=user_id)
        if fres is None or not fres["is_active"]:
            # If the file hasn't been registered yet (e.g. direct local upload in legacy test), allow owner
            return AccessDecision(True, "unregistered_owner_local", org_id=org_id, restrictions={})

        if str(fres["org_id"]) != str(org_id):
            self.record_audit(user_id, f"file:{action}", "denied_cross_org", datasource_id=fres["id"])
            if raise_on_deny:
                raise DatabaseAuthorizationError("You don't have permission to access this file.")
            return AccessDecision(False, "cross_organization_denied", org_id=org_id, registry_id=fres["id"])

        grants = self._matching_file_grants(profile, fres["id"])

        # 1. Explicit DENY always wins
        for g in grants:
            if g["effect"] == "deny" and (action in g["actions"] or "read_file" in g["actions"]):
                self.record_audit(
                    user_id, f"file:{action}", "denied_explicit_deny",
                    datasource_id=fres["id"], details={"filename": fres["filename"]},
                )
                if raise_on_deny:
                    raise DatabaseAuthorizationError("You don't have permission to access this file.")
                return AccessDecision(False, "explicit_deny_grant", org_id=org_id, registry_id=fres["id"])

        # 2. Explicit ALLOW grant
        allow_grants = [g for g in grants if g["effect"] == "allow" and action in g["actions"]]
        restrictions = self._merge_file_restrictions(grants)
        if allow_grants:
            return AccessDecision(
                True, "explicit_allow_grant",
                org_id=org_id, registry_id=fres["id"],
                canonical_db_id=fres["canonical_file_id"] or None,
                verified_identity=bool(fres["canonical_file_id"]),
                restrictions=restrictions,
            )

        # If user has an explicit strict allow grant that omits this action, deny
        for g in grants:
            if g["effect"] == "allow" and g["subject_type"] == "user" and (g.get("restrictions") or {}).get("strict_operations"):
                self.record_audit(
                    user_id, f"file:{action}", "denied_action_not_permitted",
                    datasource_id=fres["id"], details={"filename": fres["filename"]},
                )
                if raise_on_deny:
                    raise DatabaseAuthorizationError("You don't have permission to perform this action on this file.")
                return AccessDecision(False, "action_not_permitted_by_grant", org_id=org_id, registry_id=fres["id"])

        # 3. Owner default (unless explicitly revoked above)
        if int(fres["owner_user_id"]) == int(user_id):
            return AccessDecision(
                True, "file_owner_default",
                org_id=org_id, registry_id=fres["id"],
                canonical_db_id=fres["canonical_file_id"] or None,
                verified_identity=bool(fres["canonical_file_id"]),
                restrictions={},
            )

        self.record_audit(
            user_id, f"file:{action}", "denied_no_grant",
            datasource_id=fres["id"], details={"filename": fres["filename"]},
        )
        if raise_on_deny:
            raise DatabaseAuthorizationError("You don't have permission to access this file.")
        return AccessDecision(False, "no_file_grant", org_id=org_id, registry_id=fres["id"])

    # ------------------------------------------------------------------
    # Verified Analytical Usage Recording (Excludes Schema Discovery / Uploads)
    # ------------------------------------------------------------------
    def record_resource_usage(
        self,
        *,
        org_id: str,
        user_id: int,
        resource_id: str,
        resource_kind: str,
        resource_name: str,
        resource_type: str,
        activity_type: str,
        detail: str = "",
        table_or_sheet: str = "",
        execution_status: str = "success",
    ) -> None:
        if execution_status != "success":
            return
        try:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO resource_usage_events
                    (org_id, user_id, resource_id, resource_kind, resource_name, resource_type,
                     activity_type, detail, table_or_sheet, execution_status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(org_id or DEFAULT_ORG_ID),
                        int(user_id),
                        str(resource_id),
                        str(resource_kind),
                        str(resource_name),
                        str(resource_type),
                        str(activity_type),
                        str(detail or "")[:500],
                        str(table_or_sheet or "")[:255],
                        "success",
                        _now_iso(),
                    ),
                )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Admin Panel: Employee Search, Profile, Inventory, Permissions, Usage, Audit
    # ------------------------------------------------------------------
    def _active_session_user_ids(self, org_id: str) -> set[int]:
        now_dt = datetime.now(timezone.utc)
        with self._connect() as conn:
            if conn.dialect_name == "postgresql":
                rows = conn.execute("SELECT user_id FROM atlas_security.list_org_active_session_users()").fetchall()
                return {int(r["user_id"]) for r in rows}
            rows = conn.execute(
                """
                SELECT s.user_id, s.expires_at
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE (s.revoked_at IS NULL OR s.revoked_at = '')
                  AND (u.access_revoked_at IS NULL OR u.access_revoked_at = '')
                  AND (u.org_id = ? OR u.org_id IS NULL)
                """,
                (str(org_id),),
            ).fetchall()
            active: set[int] = set()
            for r in rows:
                exp_raw = str(r["expires_at"] or "").strip()
                if not exp_raw:
                    active.add(int(r["user_id"]))
                    continue
                try:
                    exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                    if exp_dt > now_dt:
                        active.add(int(r["user_id"]))
                except ValueError:
                    continue
            return active

    def search_employees(
        self,
        actor_user_id: int,
        *,
        query: str = "",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        org_id = admin_profile.get("org_id") or DEFAULT_ORG_ID
        active_uids = self._active_session_user_ids(org_id)

        q = (query or "").strip()
        q_lower = q.lower()
        q_emp_num = parse_employee_id_query(q)

        where_clauses = ["(u.org_id = ? OR (u.org_id IS NULL AND ? = ?))"]
        params: list[Any] = [str(org_id), str(org_id), DEFAULT_ORG_ID]

        if q:
            if q_emp_num is not None:
                where_clauses.append("(u.id = ? OR LOWER(u.email) LIKE ?)")
                params.extend([int(q_emp_num), f"%{q_lower}%"])
            else:
                where_clauses.append("LOWER(u.email) LIKE ?")
                params.append(f"%{q_lower}%")

        where_sql = " AND ".join(where_clauses)
        safe_size = max(1, min(100, int(page_size)))

        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM users u WHERE {where_sql}",
                tuple(params),
            ).fetchone()
            total = int(total_row["cnt"] if total_row else 0)
            total_pages = max(1, (total + safe_size - 1) // safe_size)
            safe_page = max(1, min(int(page), total_pages))
            offset = (safe_page - 1) * safe_size

            rows = conn.execute(
                f"""
                SELECT u.id, u.name, u.email, d.name AS department_name
                FROM users u
                LEFT JOIN org_departments d ON d.id = u.department_id
                WHERE {where_sql}
                ORDER BY u.id ASC
                LIMIT ? OFFSET ?
                """,
                tuple(params + [safe_size, offset]),
            ).fetchall()

        items = [
            {
                "user_id": int(row["id"]),
                "employee_id": format_employee_id(int(row["id"])),
                "name": str(row["name"] or ""),
                "email": str(row["email"] or ""),
                "logged_in_status": "Online" if int(row["id"]) in active_uids else "Offline",
                "department": str(row["department_name"] or "Unassigned"),
            }
            for row in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "total_pages": total_pages,
        }

    def get_admin_employee_details(self, actor_user_id: int, target_user_id: int) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        admin_org = admin_profile.get("org_id") or DEFAULT_ORG_ID
        target_org = target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(admin_org) != str(target_org):
            raise AdminAuthorizationError()
        # Strictly 5 profile fields only — NO current session, last login, or login timestamps.
        return {
            "user_id": int(target["id"]),
            "employee_id": format_employee_id(target["id"]),
            "full_name": str(target["name"] or ""),
            "email": str(target["email"] or ""),
            "department": str(target.get("department_name") or "Unassigned"),
            "account_status": "Revoked" if target.get("access_revoked_at") else "Active",
        }

    def _sync_org_connections_to_registry(self, org_id: str, actor_user_id: int) -> None:
        """Ensure saved database_connections in this org have corresponding approved_databases records."""
        now = _now_iso()
        with self._connect() as conn:
            conns = conn.execute(
                """
                SELECT id, user_id, org_id, registry_id, canonical_db_id, label,
                       dialect, host, port, database_name, schema_name
                FROM database_connections
                WHERE org_id = ? OR (org_id IS NULL AND ? = ?)
                """,
                (str(org_id), str(org_id), DEFAULT_ORG_ID),
            ).fetchall()
            existing_regs = conn.execute(
                "SELECT id, canonical_db_id, name FROM approved_databases WHERE org_id = ?",
                (str(org_id),),
            ).fetchall()
            by_cid = {r["canonical_db_id"]: r["id"] for r in existing_regs if r["canonical_db_id"]}
            used_names = {str(r["name"]).lower() for r in existing_regs}

            for c in conns:
                cid = c["canonical_db_id"]
                if not cid:
                    cid, _ = compute_canonical_db_id(
                        str(org_id), c["dialect"], c["host"], int(c["port"] or 0), c["database_name"], c["schema_name"] or ""
                    )
                if not cid or cid in by_cid:
                    continue
                base_name = (c["label"] or c["database_name"] or "Database").strip()
                name = base_name
                suffix = 2
                while name.lower() in used_names:
                    name = f"{base_name} ({suffix})"
                    suffix += 1
                used_names.add(name.lower())
                reg_id = f"dbreg_{uuid4().hex[:16]}"
                try:
                    conn.execute(
                        """
                        INSERT INTO approved_databases
                        (id, org_id, name, classification, min_tier_rank, dialect, host, port,
                         database_name, schema_name, canonical_db_id, access_policy_json,
                         is_active, registered_by_user_id, created_at, updated_at)
                        VALUES (?, ?, ?, 'internal', NULL, ?, ?, ?, ?, ?, ?, '{}', 1, ?, ?, ?)
                        """,
                        (
                            reg_id,
                            str(org_id),
                            name,
                            str(c["dialect"] or "mssql").lower(),
                            str(c["host"] or ""),
                            int(c["port"] or 0),
                            str(c["database_name"] or ""),
                            str(c["schema_name"] or ""),
                            cid,
                            int(actor_user_id),
                            now,
                            now,
                        ),
                    )
                    by_cid[cid] = reg_id
                except DBIntegrityError:
                    pass

    def _discover_snapshot_schema_units(self, org_id: str, canonical_id: str) -> tuple[list[str], dict[str, list[str]]]:
        """Extract discovered tables/sheets and columns from the latest published schema snapshot."""
        if not canonical_id:
            return [], {}
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT schema_json FROM schema_snapshots
                WHERE org_id = ? AND canonical_db_id = ? AND status = 'published'
                ORDER BY version_number DESC, published_at DESC
                LIMIT 1
                """,
                (str(org_id), str(canonical_id)),
            ).fetchone()
        if not row:
            return [], {}
        schema = _parse_json(row["schema_json"], {})
        tables = schema.get("tables") if isinstance(schema, dict) else {}
        if not isinstance(tables, dict):
            return [], {}
        units: list[str] = []
        cols_by_unit: dict[str, list[str]] = {}
        for tname, tinfo in tables.items():
            units.append(str(tname))
            cols: list[str] = []
            if isinstance(tinfo, dict):
                raw_cols = tinfo.get("columns")
                if isinstance(raw_cols, dict):
                    cols = [str(c) for c in raw_cols.keys()]
                elif isinstance(raw_cols, list):
                    for c in raw_cols:
                        if isinstance(c, dict) and c.get("name"):
                            cols.append(str(c["name"]))
                        elif isinstance(c, str):
                            cols.append(c)
            cols_by_unit[str(tname)] = cols
        return units, cols_by_unit

    @staticmethod
    def _compute_usage_status(last_access_iso: str | None) -> str:
        if not last_access_iso:
            return "Never used"
        try:
            dt = datetime.fromisoformat(last_access_iso.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0
            return "Used" if age_days <= 30.0 else "Not recently used"
        except Exception:
            return "Used"

    @staticmethod
    def _actions_to_ui_ops(actions: set[str], is_file: bool) -> list[str]:
        ops: list[str] = []
        mapping = OP_TO_FILE_ACTIONS if is_file else OP_TO_DB_ACTIONS
        order = FILE_OPERATIONS if is_file else DATABASE_OPERATIONS
        for label in order:
            req_acts = mapping[label]
            if any(a in actions for a in req_acts):
                ops.append(label)
        return ops

    def _effective_db_scope(self, target_profile: dict[str, Any], reg: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        """Compute effective access status and scope for a database resource."""
        read_dec = self.authorize_registry_database(target_profile["id"], reg["id"], "read_schema")
        query_dec = self.authorize_registry_database(target_profile["id"], reg["id"], "execute_query")
        export_dec = self.authorize_registry_database(target_profile["id"], reg["id"], "export_results")
        dash_dec = self.authorize_registry_database(target_profile["id"], reg["id"], "dashboard_refresh")
        granted = bool(read_dec.allowed or query_dec.allowed or export_dec.allowed or dash_dec.allowed)
        ops: list[str] = []
        if read_dec.allowed:
            ops.append("Read")
        if query_dec.allowed:
            ops.append("AI Query")
        if export_dec.allowed:
            ops.append("Export")
        if dash_dec.allowed:
            ops.append("Dashboard Refresh")

        restrictions = query_dec.restrictions or read_dec.restrictions or {}
        allowed_units = list(restrictions.get("allowed_tables") or [])
        denied_cols_map = restrictions.get("denied_columns") or {}
        restricted_cols: list[str] = []
        if isinstance(denied_cols_map, dict):
            seen: set[str] = set()
            for cols in denied_cols_map.values():
                for c in (cols or []):
                    if c not in seen:
                        seen.add(c)
                        restricted_cols.append(c)

        if not granted:
            summary = "No active access"
        else:
            unit_part = f"{len(allowed_units)} table(s)" if allowed_units else "All tables"
            col_part = f", {len(restricted_cols)} restricted col(s)" if restricted_cols else ""
            op_part = ", ".join(ops) if ops else "Read"
            summary = f"{unit_part}{col_part} · {op_part}"

        return granted, {
            "allowed_units": allowed_units,
            "restricted_columns": restricted_cols,
            "operations": ops,
            "summary": summary,
        }

    def _effective_file_scope(self, target_profile: dict[str, Any], fres: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        read_dec = self.authorize_file_resource(target_profile["id"], fres["id"], "read_file")
        query_dec = self.authorize_file_resource(target_profile["id"], fres["id"], "execute_query")
        export_dec = self.authorize_file_resource(target_profile["id"], fres["id"], "export_results")
        dash_dec = self.authorize_file_resource(target_profile["id"], fres["id"], "dashboard_refresh")
        granted = bool(read_dec.allowed or query_dec.allowed or export_dec.allowed or dash_dec.allowed)
        ops: list[str] = []
        if read_dec.allowed:
            ops.append("Read")
        if query_dec.allowed:
            ops.append("AI Query")
        if export_dec.allowed:
            ops.append("Export")
        if dash_dec.allowed:
            ops.append("Dashboard Refresh")

        restrictions = read_dec.restrictions or query_dec.restrictions or {}
        allowed_units = list(restrictions.get("allowed_sheets") or [])
        restricted_cols: list[str] = []
        if isinstance(restrictions.get("denied_columns_flat"), list):
            restricted_cols = list(restrictions["denied_columns_flat"])
        elif isinstance(restrictions.get("denied_columns"), dict):
            seen: set[str] = set()
            for cols in restrictions["denied_columns"].values():
                for c in (cols or []):
                    if c not in seen:
                        seen.add(c)
                        restricted_cols.append(c)

        if not granted:
            summary = "No active access"
        else:
            if fres["resource_type"] == "csv":
                unit_part = "CSV dataset"
            else:
                unit_part = f"{len(allowed_units)} sheet(s)" if allowed_units else "All sheets"
            col_part = f", {len(restricted_cols)} restricted col(s)" if restricted_cols else ""
            op_part = ", ".join(ops) if ops else "Read"
            summary = f"{unit_part}{col_part} · {op_part}"

        return granted, {
            "allowed_units": allowed_units,
            "restricted_columns": restricted_cols,
            "operations": ops,
            "summary": summary,
        }

    def list_employee_resources(
        self,
        actor_user_id: int,
        target_user_id: int,
        *,
        type_filter: str = "all",
        access_filter: str = "all",
        search: str = "",
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        org_id = admin_profile.get("org_id") or target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(org_id) != str(target.get("org_id") or DEFAULT_ORG_ID):
            raise AdminAuthorizationError()

        self._sync_org_connections_to_registry(org_id, actor_user_id)

        # Fetch last successful analytical usage per resource_id for this employee
        last_usage_by_res: dict[str, str] = {}
        with self._connect() as conn:
            urows = conn.execute(
                """
                SELECT resource_id, MAX(created_at) AS last_ts
                FROM resource_usage_events
                WHERE org_id = ? AND user_id = ? AND execution_status = 'success'
                GROUP BY resource_id
                """,
                (str(org_id), int(target_user_id)),
            ).fetchall()
            for ur in urows:
                if ur["last_ts"]:
                    last_usage_by_res[str(ur["resource_id"])] = str(ur["last_ts"])

            db_rows = conn.execute(
                "SELECT * FROM approved_databases WHERE org_id = ? AND is_active = 1 ORDER BY name ASC",
                (str(org_id),),
            ).fetchall()
            file_rows = conn.execute(
                "SELECT * FROM org_file_resources WHERE org_id = ? AND is_active = 1 ORDER BY original_filename ASC",
                (str(org_id),),
            ).fetchall()

        resources: list[dict[str, Any]] = []
        for row in db_rows:
            reg = self._registry_dict(row)
            granted, scope = self._effective_db_scope(target, reg)
            units, cols_by_unit = self._discover_snapshot_schema_units(org_id, reg["canonical_db_id"])
            flat_cols: list[str] = []
            seen_c: set[str] = set()
            for cols in cols_by_unit.values():
                for c in cols:
                    if c not in seen_c:
                        seen_c.add(c)
                        flat_cols.append(c)
            last_ts = last_usage_by_res.get(reg["id"])
            resources.append({
                "resource_id": reg["id"],
                "resource_kind": "database",
                "name": reg["name"],
                "resource_type": DIALECT_LABELS.get(str(reg["dialect"]).lower(), str(reg["dialect"]).upper()),
                "dialect": reg["dialect"],
                "access_status": "Granted" if granted else "Revoked",
                "usage_status": self._compute_usage_status(last_ts),
                "last_successful_access": last_ts,
                "permission_scope": scope,
                "units_label": "Tables",
                "available_units": units,
                "available_columns": flat_cols,
                "columns_by_unit": cols_by_unit,
                "supported_operations": list(DATABASE_OPERATIONS),
            })

        for row in file_rows:
            fres = self._file_resource_dict(row)
            granted, scope = self._effective_file_scope(target, fres)
            units = list(fres["sheets"])
            cols_by_unit = dict(fres["columns_by_sheet"])
            if not units and fres["canonical_file_id"]:
                snap_units, snap_cols = self._discover_snapshot_schema_units(org_id, fres["canonical_file_id"])
                units = snap_units
                cols_by_unit = snap_cols
            flat_cols = []
            seen_fc: set[str] = set()
            for cols in cols_by_unit.values():
                for c in cols:
                    if c not in seen_fc:
                        seen_fc.add(c)
                        flat_cols.append(c)
            last_ts = last_usage_by_res.get(fres["id"])
            resources.append({
                "resource_id": fres["id"],
                "resource_kind": "file",
                "name": fres["original_filename"] or fres["filename"],
                "filename": fres["filename"],
                "resource_type": "CSV File" if fres["resource_type"] == "csv" else "Excel Workbook",
                "file_type": fres["resource_type"],
                "access_status": "Granted" if granted else "Revoked",
                "usage_status": self._compute_usage_status(last_ts),
                "last_successful_access": last_ts,
                "permission_scope": scope,
                "units_label": "Columns" if fres["resource_type"] == "csv" else "Sheets",
                "available_units": [] if fres["resource_type"] == "csv" else units,
                "available_columns": flat_cols,
                "columns_by_unit": cols_by_unit,
                "supported_operations": list(FILE_OPERATIONS),
            })

        # Apply filters
        tf = (type_filter or "all").strip().lower()
        af = (access_filter or "all").strip().lower()
        sq = (search or "").strip().lower()

        filtered = []
        for item in resources:
            if tf == "databases" and item["resource_kind"] != "database":
                continue
            if tf == "files" and item["resource_kind"] != "file":
                continue
            if af == "granted" and item["access_status"] != "Granted":
                continue
            if af == "revoked" and item["access_status"] != "Revoked":
                continue
            if sq and sq not in item["name"].lower() and sq not in item["resource_type"].lower():
                continue
            filtered.append(item)

        return {"items": filtered, "total": len(filtered), "total_all": len(resources)}

    def set_employee_resource_permissions(
        self,
        actor_user_id: int,
        target_user_id: int,
        resource_id: str,
        *,
        allowed_units: list[str] | None = None,
        restricted_columns: list[str] | None = None,
        operations: list[str] | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        org_id = admin_profile.get("org_id") or target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(org_id) != str(target.get("org_id") or DEFAULT_ORG_ID):
            raise AdminAuthorizationError()

        clean_reason = (reason or "").strip() or "Administrative permission update"
        clean_ops = [str(o).strip() for o in (operations or []) if str(o).strip()]
        if not clean_ops:
            raise ValueError("Select at least one permitted operation.")

        # Determine whether resource_id is a database or file
        reg = self.get_registered_database(resource_id)
        if reg is not None:
            if str(reg["org_id"]) != str(org_id) or not reg["is_active"]:
                raise ValueError("Database resource not found in organization.")
            invalid_ops = [o for o in clean_ops if o not in OP_TO_DB_ACTIONS]
            if invalid_ops:
                raise ValueError(f"Unsupported database operation(s): {', '.join(invalid_ops)}")

            units, cols_by_unit = self._discover_snapshot_schema_units(org_id, reg["canonical_db_id"])
            clean_units = [str(u).strip() for u in (allowed_units or []) if str(u).strip()]
            if units and clean_units:
                known_lower = {u.lower() for u in units}
                bad_units = [u for u in clean_units if u.lower() not in known_lower]
                if bad_units:
                    raise ValueError(f"Invalid table(s) for this database: {', '.join(bad_units)}")

            clean_restricted = [str(c).strip() for c in (restricted_columns or []) if str(c).strip()]
            denied_cols_map: dict[str, list[str]] = {}
            if clean_restricted:
                target_tables = clean_units or units or ["*"]
                for tbl in target_tables:
                    if tbl == "*" or not cols_by_unit:
                        denied_cols_map[tbl.lower()] = sorted({c.lower() for c in clean_restricted})
                    else:
                        tbl_cols = {c.lower() for c in cols_by_unit.get(tbl, [])}
                        matched_cols = sorted({c.lower() for c in clean_restricted if not tbl_cols or c.lower() in tbl_cols})
                        if matched_cols:
                            denied_cols_map[tbl.lower()] = matched_cols

            backend_actions: set[str] = set()
            for op in clean_ops:
                backend_actions.update(OP_TO_DB_ACTIONS[op])

            was_granted, _ = self._effective_db_scope(target, reg)
            restrictions: dict[str, Any] = {"strict_operations": True}
            if clean_units:
                restrictions["allowed_tables"] = clean_units
            if denied_cols_map:
                restrictions["denied_columns"] = denied_cols_map

            now = _now_iso()
            grant_id = f"grant_{uuid4().hex[:16]}"
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE database_access_grants
                    SET revoked_at = ?, updated_at = ?
                    WHERE org_id = ? AND registry_id = ? AND subject_type = 'user' AND subject_id = ? AND revoked_at IS NULL
                    """,
                    (now, now, str(org_id), reg["id"], str(target_user_id)),
                )
                conn.execute(
                    """
                    INSERT INTO database_access_grants
                    (id, org_id, registry_id, subject_type, subject_id, actions_json,
                     effect, restrictions_json, granted_by_user_id, revoked_at, created_at, updated_at)
                    VALUES (?, ?, ?, 'user', ?, ?, 'allow', ?, ?, NULL, ?, ?)
                    """,
                    (
                        grant_id,
                        str(org_id),
                        reg["id"],
                        str(target_user_id),
                        json.dumps(sorted(backend_actions)),
                        json.dumps(restrictions),
                        int(actor_user_id),
                        now,
                        now,
                    ),
                )

            event_type = "admin_permissions_modified" if was_granted else "admin_access_granted"
            action_label = "Permissions Modified" if was_granted else "Access Granted"
            self.record_audit(
                actor_user_id,
                event_type,
                "success",
                datasource_id=reg["id"],
                details={
                    "target_user_id": int(target_user_id),
                    "target_employee_id": format_employee_id(target_user_id),
                    "resource_id": reg["id"],
                    "resource_name": reg["name"],
                    "resource_type": DIALECT_LABELS.get(str(reg["dialect"]).lower(), str(reg["dialect"]).upper()),
                    "action_label": action_label,
                    "admin_user_id": int(actor_user_id),
                    "admin_name": admin_profile.get("name") or admin_profile.get("email") or "Administrator",
                    "reason": clean_reason,
                    "operations": clean_ops,
                },
            )
            granted, scope = self._effective_db_scope(target, reg)
            return {"ok": True, "resource_id": reg["id"], "access_status": "Granted" if granted else "Revoked", "permission_scope": scope}

        fres = self.get_file_resource(resource_id)
        if fres is None or str(fres["org_id"]) != str(org_id) or not fres["is_active"]:
            raise ValueError("Resource not found in organization.")

        invalid_ops = [o for o in clean_ops if o not in OP_TO_FILE_ACTIONS]
        if invalid_ops:
            raise ValueError(f"Unsupported file operation(s): {', '.join(invalid_ops)}")

        clean_units = [str(u).strip() for u in (allowed_units or []) if str(u).strip()]
        if fres["resource_type"] == "excel" and fres["sheets"] and clean_units:
            known_sheets = {s.lower() for s in fres["sheets"]}
            bad_sheets = [u for u in clean_units if u.lower() not in known_sheets]
            if bad_sheets:
                raise ValueError(f"Invalid worksheet(s) for this workbook: {', '.join(bad_sheets)}")

        clean_restricted = [str(c).strip() for c in (restricted_columns or []) if str(c).strip()]
        backend_actions = set()
        for op in clean_ops:
            backend_actions.update(OP_TO_FILE_ACTIONS[op])

        was_granted, _ = self._effective_file_scope(target, fres)
        restrictions = {"strict_operations": True}
        if fres["resource_type"] == "excel" and clean_units:
            restrictions["allowed_sheets"] = clean_units
        if clean_restricted:
            restrictions["denied_columns"] = sorted({c.lower() for c in clean_restricted})

        now = _now_iso()
        grant_id = f"fgrant_{uuid4().hex[:16]}"
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE file_access_grants
                SET revoked_at = ?, updated_at = ?
                WHERE org_id = ? AND file_resource_id = ? AND subject_type = 'user' AND subject_id = ? AND revoked_at IS NULL
                """,
                (now, now, str(org_id), fres["id"], str(target_user_id)),
            )
            conn.execute(
                """
                INSERT INTO file_access_grants
                (id, org_id, file_resource_id, subject_type, subject_id, actions_json,
                 effect, restrictions_json, granted_by_user_id, revoked_at, created_at, updated_at)
                VALUES (?, ?, ?, 'user', ?, ?, 'allow', ?, ?, NULL, ?, ?)
                """,
                (
                    grant_id,
                    str(org_id),
                    fres["id"],
                    str(target_user_id),
                    json.dumps(sorted(backend_actions)),
                    json.dumps(restrictions),
                    int(actor_user_id),
                    now,
                    now,
                ),
            )

        event_type = "admin_permissions_modified" if was_granted else "admin_access_granted"
        action_label = "Permissions Modified" if was_granted else "Access Granted"
        self.record_audit(
            actor_user_id,
            event_type,
            "success",
            datasource_id=fres["id"],
            details={
                "target_user_id": int(target_user_id),
                "target_employee_id": format_employee_id(target_user_id),
                "resource_id": fres["id"],
                "resource_name": fres["original_filename"] or fres["filename"],
                "resource_type": "CSV File" if fres["resource_type"] == "csv" else "Excel Workbook",
                "action_label": action_label,
                "admin_user_id": int(actor_user_id),
                "admin_name": admin_profile.get("name") or admin_profile.get("email") or "Administrator",
                "reason": clean_reason,
                "operations": clean_ops,
            },
        )
        granted, scope = self._effective_file_scope(target, fres)
        return {"ok": True, "resource_id": fres["id"], "access_status": "Granted" if granted else "Revoked", "permission_scope": scope}

    def revoke_employee_resource_access(
        self,
        actor_user_id: int,
        target_user_id: int,
        resource_id: str,
        *,
        reason: str = "",
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        org_id = admin_profile.get("org_id") or target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(org_id) != str(target.get("org_id") or DEFAULT_ORG_ID):
            raise AdminAuthorizationError()

        clean_reason = (reason or "").strip()
        now = _now_iso()

        reg = self.get_registered_database(resource_id)
        if reg is not None:
            if str(reg["org_id"]) != str(org_id) or not reg["is_active"]:
                raise ValueError("Database resource not found in organization.")
            deny_id = f"grant_{uuid4().hex[:16]}"
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE database_access_grants
                    SET revoked_at = ?, updated_at = ?
                    WHERE org_id = ? AND registry_id = ? AND subject_type = 'user' AND subject_id = ? AND revoked_at IS NULL
                    """,
                    (now, now, str(org_id), reg["id"], str(target_user_id)),
                )
                conn.execute(
                    """
                    INSERT INTO database_access_grants
                    (id, org_id, registry_id, subject_type, subject_id, actions_json,
                     effect, restrictions_json, granted_by_user_id, revoked_at, created_at, updated_at)
                    VALUES (?, ?, ?, 'user', ?, ?, 'deny', '{}', ?, NULL, ?, ?)
                    """,
                    (
                        deny_id,
                        str(org_id),
                        reg["id"],
                        str(target_user_id),
                        json.dumps(sorted(DATA_ACTIONS)),
                        int(actor_user_id),
                        now,
                        now,
                    ),
                )
            self.record_audit(
                actor_user_id,
                "admin_access_revoked",
                "revoked",
                datasource_id=reg["id"],
                details={
                    "target_user_id": int(target_user_id),
                    "target_employee_id": format_employee_id(target_user_id),
                    "resource_id": reg["id"],
                    "resource_name": reg["name"],
                    "resource_type": DIALECT_LABELS.get(str(reg["dialect"]).lower(), str(reg["dialect"]).upper()),
                    "action_label": "Access Revoked",
                    "admin_user_id": int(actor_user_id),
                    "admin_name": admin_profile.get("name") or admin_profile.get("email") or "Administrator",
                    "reason": clean_reason,
                },
            )
            return {"ok": True, "resource_id": reg["id"], "access_status": "Revoked"}

        fres = self.get_file_resource(resource_id)
        if fres is None or str(fres["org_id"]) != str(org_id) or not fres["is_active"]:
            raise ValueError("Resource not found in organization.")

        deny_id = f"fgrant_{uuid4().hex[:16]}"
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE file_access_grants
                SET revoked_at = ?, updated_at = ?
                WHERE org_id = ? AND file_resource_id = ? AND subject_type = 'user' AND subject_id = ? AND revoked_at IS NULL
                """,
                (now, now, str(org_id), fres["id"], str(target_user_id)),
            )
            conn.execute(
                """
                INSERT INTO file_access_grants
                (id, org_id, file_resource_id, subject_type, subject_id, actions_json,
                 effect, restrictions_json, granted_by_user_id, revoked_at, created_at, updated_at)
                VALUES (?, ?, ?, 'user', ?, ?, 'deny', '{}', ?, NULL, ?, ?)
                """,
                (
                    deny_id,
                    str(org_id),
                    fres["id"],
                    str(target_user_id),
                    json.dumps(sorted(DATA_ACTIONS)),
                    int(actor_user_id),
                    now,
                    now,
                ),
            )
        self.record_audit(
            actor_user_id,
            "admin_access_revoked",
            "revoked",
            datasource_id=fres["id"],
            details={
                "target_user_id": int(target_user_id),
                "target_employee_id": format_employee_id(target_user_id),
                "resource_id": fres["id"],
                "resource_name": fres["original_filename"] or fres["filename"],
                "resource_type": "CSV File" if fres["resource_type"] == "csv" else "Excel Workbook",
                "action_label": "Access Revoked",
                "admin_user_id": int(actor_user_id),
                "admin_name": admin_profile.get("name") or admin_profile.get("email") or "Administrator",
                "reason": clean_reason,
            },
        )
        return {"ok": True, "resource_id": fres["id"], "access_status": "Revoked"}

    def list_employee_usage(
        self,
        actor_user_id: int,
        target_user_id: int,
        *,
        resource_type: str = "",
        activity_type: str = "",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        org_id = admin_profile.get("org_id") or target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(org_id) != str(target.get("org_id") or DEFAULT_ORG_ID):
            raise AdminAuthorizationError()

        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, resource_id, resource_kind, resource_name, resource_type,
                       activity_type, detail, table_or_sheet, execution_status, created_at
                FROM resource_usage_events
                WHERE org_id = ? AND user_id = ? AND execution_status = 'success'
                ORDER BY created_at DESC, id DESC
                """,
                (str(org_id), int(target_user_id)),
            ).fetchall()

        rt_filter = (resource_type or "").strip().lower()
        at_filter = (activity_type or "").strip().lower()
        items = []
        for r in rows:
            if rt_filter and rt_filter != "all" and rt_filter not in str(r["resource_type"]).lower() and rt_filter != str(r["resource_kind"]).lower():
                continue
            if at_filter and at_filter != "all" and at_filter not in str(r["activity_type"]).lower():
                continue
            items.append({
                "id": int(r["id"]),
                "resource_id": r["resource_id"],
                "resource_kind": r["resource_kind"],
                "resource_name": r["resource_name"],
                "resource_type": r["resource_type"],
                "activity_type": r["activity_type"],
                "detail": r["detail"],
                "table_or_sheet": r["table_or_sheet"],
                "execution_status": r["execution_status"],
                "timestamp": r["created_at"],
            })

        total = len(items)
        safe_size = max(1, min(100, int(page_size)))
        total_pages = max(1, (total + safe_size - 1) // safe_size)
        safe_page = max(1, min(int(page), total_pages))
        start = (safe_page - 1) * safe_size
        return {
            "items": items[start:start + safe_size],
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "total_pages": total_pages,
        }

    def list_employee_audit_history(
        self,
        actor_user_id: int,
        target_user_id: int,
        *,
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        admin_profile = self.require_admin(actor_user_id, "manage_org_policies")
        target = self.get_employee_profile(target_user_id)
        if not target:
            raise ValueError("Employee not found.")
        org_id = admin_profile.get("org_id") or target.get("org_id") or DEFAULT_ORG_ID
        if not admin_profile.get("is_platform_admin") and str(org_id) != str(target.get("org_id") or DEFAULT_ORG_ID):
            raise AdminAuthorizationError()

        admin_events = (
            "admin_access_granted",
            "admin_permissions_modified",
            "admin_access_revoked",
            "database_grant_created",
            "database_grant_revoked",
            "employee_access_revoked",
        )
        placeholders = ", ".join(["?"] * len(admin_events))
        safe_size = max(1, min(100, int(page_size)))
        with self._connect() as conn:
            total_row = conn.execute(
                f"""
                SELECT COUNT(*) AS cnt
                FROM security_audit_log
                WHERE event_type IN ({placeholders}) AND target_user_id = ?
                """,
                (*admin_events, int(target_user_id)),
            ).fetchone()
            total = int(total_row["cnt"] if total_row else 0)
            total_pages = max(1, (total + safe_size - 1) // safe_size)
            safe_page = max(1, min(int(page), total_pages))
            offset = (safe_page - 1) * safe_size

            rows = conn.execute(
                f"""
                SELECT id, user_id, event_type, datasource_id, outcome, details_json, created_at
                FROM security_audit_log
                WHERE event_type IN ({placeholders}) AND target_user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                (*admin_events, int(target_user_id), safe_size, offset),
            ).fetchall()

        items: list[dict[str, Any]] = []
        for row in rows:
            details = _parse_json(row["details_json"], {})
            action_label = details.get("action_label")
            if not action_label:
                if row["event_type"] in ("admin_access_revoked", "database_grant_revoked", "employee_access_revoked"):
                    action_label = "Access Revoked"
                elif row["event_type"] == "admin_permissions_modified":
                    action_label = "Permissions Modified"
                else:
                    action_label = "Access Granted"
            items.append({
                "id": int(row["id"]),
                "action": action_label,
                "resource": str(details.get("resource_name") or row["datasource_id"] or "Employee Account"),
                "resource_id": str(details.get("resource_id") or row["datasource_id"] or ""),
                "administrator": str(details.get("admin_name") or f"Admin #{row['user_id']}"),
                "timestamp": str(row["created_at"]),
                "reason": str(details.get("reason") or ""),
            })

        return {
            "items": items,
            "total": total,
            "page": safe_page,
            "page_size": safe_size,
            "total_pages": total_pages,
        }
