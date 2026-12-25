"""Immutable Schema Snapshot Catalog, DB-Backed Build Leases, and Copy-on-Write Employee Instances."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import logging
from pathlib import Path
import time
from typing import Any, Callable
from uuid import uuid4

from config import (
    ATLAS_SCHEMA_BUILD_LEASE_SECONDS,
    ATLAS_SCHEMA_BUILDER_VERSION,
    ATLAS_SCHEMA_REUSE_ENABLED,
    DB_PATH,
    OLLAMA_SCHEMA_MODEL,
)
from db.engine import DBIntegrityError, connect as db_connect, ensure_schema
from metadata.schema_engine import (
    DatasourceSchemaAssembler,
    ParallelTableSchemaBuilder,
    compute_canonical_structural_fingerprint,
    compute_visibility_fingerprint,
    project_schema_for_restrictions,
)

LOG = logging.getLogger("atlas.schema_catalog")


def _emit_reuse_event(event: str, **fields: Any) -> dict[str, Any]:
    """Emit structured, secret-free schema snapshot reuse observability log."""
    payload = {
        "event": event,
        **{k: v for k, v in fields.items() if k not in {"password", "secret", "token", "credentials", "dsn"}},
    }
    LOG.info("schema_reuse_event %s", json.dumps(payload, sort_keys=True, default=str))
    return payload


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_json(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        val = json.loads(raw)
        return val if isinstance(val, type(default)) else default
    except (ValueError, TypeError):
        return default


def build_lease_key(
    org_id: str,
    canonical_db_id: str,
    structural_fingerprint: str,
    visibility_fingerprint: str,
    builder_version: str,
    model_version: str,
) -> str:
    raw = "|".join([
        str(org_id),
        str(canonical_db_id),
        str(structural_fingerprint),
        str(visibility_fingerprint),
        str(builder_version),
        str(model_version),
    ])
    return f"lease_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:32]}"


class SchemaBuildCoordinator:
    """Database-backed distributed lease coordinator preventing duplicate simultaneous builds."""

    def __init__(self, db_path: str | Path = DB_PATH, *, default_ttl_seconds: float = ATLAS_SCHEMA_BUILD_LEASE_SECONDS):
        self.db_path = str(db_path)
        self.default_ttl_seconds = max(5.0, float(default_ttl_seconds))
        ensure_schema(self.db_path)

    def acquire_lease(
        self,
        lease_key: str,
        owner_id: str,
        *,
        snapshot_id: str | None = None,
        ttl_seconds: float | None = None,
    ) -> bool:
        ttl = max(1.0, float(ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds))
        now = time.time()
        expires = now + ttl
        with db_connect(self.db_path) as conn:
            # Clean up expired or already-released lease for this key before atomic insert
            conn.execute(
                "DELETE FROM schema_build_leases WHERE lease_key = ? AND (expires_at <= ? OR status != 'active')",
                (lease_key, now),
            )
            try:
                conn.execute(
                    """
                    INSERT INTO schema_build_leases
                    (lease_key, owner_id, snapshot_id, status, acquired_at, expires_at, heartbeat_at)
                    VALUES (?, ?, ?, 'active', ?, ?, ?)
                    """,
                    (lease_key, owner_id, snapshot_id, now, expires, now),
                )
                return True
            except DBIntegrityError:
                return False
            except Exception as exc:
                if "unique" in str(exc).lower() or "constraint" in str(exc).lower() or "primary key" in str(exc).lower():
                    return False
                raise

    def heartbeat(self, lease_key: str, owner_id: str, *, ttl_seconds: float | None = None) -> bool:
        ttl = max(1.0, float(ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds))
        now = time.time()
        with db_connect(self.db_path) as conn:
            rc = conn.execute(
                """
                UPDATE schema_build_leases
                SET heartbeat_at = ?, expires_at = ?
                WHERE lease_key = ? AND owner_id = ? AND status = 'active'
                """,
                (now, now + ttl, lease_key, owner_id),
            ).rowcount
        return bool(rc)

    def release_lease(self, lease_key: str, owner_id: str) -> None:
        with db_connect(self.db_path) as conn:
            conn.execute(
                "DELETE FROM schema_build_leases WHERE lease_key = ? AND owner_id = ?",
                (lease_key, owner_id),
            )

    def is_lease_active(self, lease_key: str) -> bool:
        now = time.time()
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT expires_at, status FROM schema_build_leases WHERE lease_key = ?",
                (lease_key,),
            ).fetchone()
        return bool(row and row["status"] == "active" and float(row["expires_at"]) > now)

    def wait_for_release(self, lease_key: str, *, timeout_seconds: float = 30.0, poll_interval: float = 0.05) -> bool:
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        while time.monotonic() < deadline:
            if not self.is_lease_active(lease_key):
                return True
            time.sleep(poll_interval)
        return not self.is_lease_active(lease_key)


class ImmutableSnapshotCatalog:
    """System-managed, immutable, versioned reusable schema snapshot catalog.

    - Snapshots are owned by the organization/system, NEVER by an individual employee account.
    - Once published, a snapshot's schema_json is never overwritten; schema drift publishes a new version
      and marks the prior version `superseded`.
    """

    def __init__(self, db_path: str | Path = DB_PATH):
        self.db_path = str(db_path)
        ensure_schema(self.db_path)

    def _row_to_dict(self, row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "org_id": row["org_id"],
            "canonical_db_id": row["canonical_db_id"],
            "dialect": row["dialect"],
            "structural_fingerprint": row["structural_fingerprint"],
            "visibility_fingerprint": row["visibility_fingerprint"],
            "builder_version": row["builder_version"],
            "model_version": row["model_version"],
            "version_number": int(row["version_number"]),
            "status": row["status"],
            "schema": _parse_json(row["schema_json"], {}),
            "validation": _parse_json(row["validation_json"], {}),
            "provenance": _parse_json(row["provenance_json"], {}),
            "created_at": row["created_at"],
            "published_at": row["published_at"],
            "superseded_at": row["superseded_at"],
        }

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        with db_connect(self.db_path) as conn:
            row = conn.execute("SELECT * FROM schema_snapshots WHERE id = ?", (str(snapshot_id),)).fetchone()
        return self._row_to_dict(row) if row else None

    def find_compatible_snapshot(
        self,
        *,
        org_id: str,
        canonical_db_id: str,
        structural_fingerprint: str,
        visibility_fingerprint: str,
        builder_version: str = ATLAS_SCHEMA_BUILDER_VERSION,
        model_version: str = OLLAMA_SCHEMA_MODEL,
    ) -> dict[str, Any] | None:
        """Exact compatibility match across all 7 required snapshot criteria."""
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM schema_snapshots
                WHERE org_id = ?
                  AND canonical_db_id = ?
                  AND structural_fingerprint = ?
                  AND visibility_fingerprint = ?
                  AND builder_version = ?
                  AND model_version = ?
                  AND status = 'published'
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (
                    str(org_id),
                    str(canonical_db_id),
                    str(structural_fingerprint),
                    str(visibility_fingerprint),
                    str(builder_version),
                    str(model_version),
                ),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def find_superset_snapshot_for_projection(
        self,
        *,
        org_id: str,
        canonical_db_id: str,
        visible_table_names: set[str],
        builder_version: str = ATLAS_SCHEMA_BUILDER_VERSION,
        model_version: str = OLLAMA_SCHEMA_MODEL,
    ) -> dict[str, Any] | None:
        """Find a published snapshot for the same org + canonical DB containing a superset of visible tables."""
        with db_connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM schema_snapshots
                WHERE org_id = ?
                  AND canonical_db_id = ?
                  AND builder_version = ?
                  AND model_version = ?
                  AND status = 'published'
                ORDER BY version_number DESC
                LIMIT 5
                """,
                (str(org_id), str(canonical_db_id), str(builder_version), str(model_version)),
            ).fetchall()
        for row in rows:
            snap = self._row_to_dict(row)
            snap_tables = set((snap["schema"].get("tables") or {}).keys())
            if visible_table_names and visible_table_names <= snap_tables:
                return snap
        return None

    def get_latest_published(self, org_id: str, canonical_db_id: str) -> dict[str, Any] | None:
        """Latest published snapshot for incremental table-level reuse across schema drift."""
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM schema_snapshots
                WHERE org_id = ? AND canonical_db_id = ? AND status = 'published'
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (str(org_id), str(canonical_db_id)),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def diagnose_snapshot_mismatch(
        self,
        *,
        org_id: str,
        canonical_db_id: str,
        structural_fingerprint: str,
        visibility_fingerprint: str,
        builder_version: str,
        model_version: str,
    ) -> dict[str, Any]:
        """Inspect latest published snapshot for (org_id, canonical_db_id) and list exact differing fields."""
        latest = self.get_latest_published(org_id, canonical_db_id)
        if latest is None:
            return {
                "reason": "no_published_snapshot_for_database",
                "differing_fields": ["snapshot_absent"],
                "candidate_snapshot_id": None,
            }
        diffs: list[str] = []
        if latest["structural_fingerprint"] != str(structural_fingerprint):
            diffs.append("structural_fingerprint")
        if latest["visibility_fingerprint"] != str(visibility_fingerprint):
            diffs.append("visibility_fingerprint")
        if latest["builder_version"] != str(builder_version):
            diffs.append("builder_version")
        if latest["model_version"] != str(model_version):
            diffs.append("model_version")
        return {
            "reason": f"compatibility_mismatch:{','.join(diffs)}" if diffs else "unknown_mismatch",
            "differing_fields": diffs,
            "candidate_snapshot_id": latest["id"],
            "candidate_version": latest["version_number"],
        }

    def create_building_snapshot(
        self,
        *,
        org_id: str,
        canonical_db_id: str,
        dialect: str,
        structural_fingerprint: str,
        visibility_fingerprint: str,
        builder_version: str = ATLAS_SCHEMA_BUILDER_VERSION,
        model_version: str = OLLAMA_SCHEMA_MODEL,
        provenance: dict[str, Any] | None = None,
    ) -> str:
        snap_id = f"snap_{uuid4().hex[:16]}"
        now = _now_iso()
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(version_number), 0) AS max_ver FROM schema_snapshots WHERE org_id = ? AND canonical_db_id = ?",
                (str(org_id), str(canonical_db_id)),
            ).fetchone()
            next_ver = int(row["max_ver"]) + 1 if row else 1
            conn.execute(
                """
                INSERT INTO schema_snapshots
                (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint,
                 builder_version, model_version, version_number, status, schema_json, validation_json,
                 provenance_json, created_at, published_at, superseded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'building', '{}', '{}', ?, ?, NULL, NULL)
                """,
                (
                    snap_id,
                    str(org_id),
                    str(canonical_db_id),
                    str(dialect),
                    str(structural_fingerprint),
                    str(visibility_fingerprint),
                    str(builder_version),
                    str(model_version),
                    next_ver,
                    json.dumps(provenance or {}),
                    now,
                ),
            )
        return snap_id

    def publish_snapshot(
        self,
        snapshot_id: str,
        *,
        schema_dict: dict[str, Any],
        structural_fingerprint: str,
        visibility_fingerprint: str,
        validation_report: dict[str, Any],
        is_restricted: bool = False,
    ) -> dict[str, Any]:
        """Atomically publish a validated snapshot and supersede older published versions (immutable once published)."""
        now = _now_iso()
        with db_connect(self.db_path) as conn:
            current = conn.execute("SELECT org_id, canonical_db_id, status FROM schema_snapshots WHERE id = ?", (snapshot_id,)).fetchone()
            if not current:
                raise ValueError(f"Snapshot {snapshot_id} not found.")
            if current["status"] == "published":
                raise RuntimeError("Published schema snapshots are immutable and cannot be overwritten.")

            # Mark prior published snapshots as superseded:
            # - Always supersede older snapshots with identical visibility_fingerprint
            # - For unrestricted canonical schema drift, also supersede older drifted snapshots of the same DB
            if not is_restricted:
                conn.execute(
                    """
                    UPDATE schema_snapshots
                    SET status = 'superseded', superseded_at = ?
                    WHERE org_id = ? AND canonical_db_id = ?
                      AND (visibility_fingerprint = ? OR structural_fingerprint != ?)
                      AND status = 'published' AND id != ?
                    """,
                    (now, current["org_id"], current["canonical_db_id"], visibility_fingerprint, structural_fingerprint, snapshot_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE schema_snapshots
                    SET status = 'superseded', superseded_at = ?
                    WHERE org_id = ? AND canonical_db_id = ? AND visibility_fingerprint = ?
                      AND status = 'published' AND id != ?
                    """,
                    (now, current["org_id"], current["canonical_db_id"], visibility_fingerprint, snapshot_id),
                )
            conn.execute(
                """
                UPDATE schema_snapshots
                SET status = 'published',
                    structural_fingerprint = ?,
                    visibility_fingerprint = ?,
                    schema_json = ?,
                    validation_json = ?,
                    published_at = ?
                WHERE id = ?
                """,
                (
                    structural_fingerprint,
                    visibility_fingerprint,
                    json.dumps(schema_dict, default=str),
                    json.dumps(validation_report, default=str),
                    now,
                    snapshot_id,
                ),
            )
        return self.get_snapshot(snapshot_id)  # type: ignore[return-value]

    def mark_snapshot_failed(self, snapshot_id: str, validation_report: dict[str, Any]) -> None:
        with db_connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE schema_snapshots
                SET status = 'failed', validation_json = ?
                WHERE id = ? AND status != 'published'
                """,
                (json.dumps(validation_report, default=str), snapshot_id),
            )

    def list_snapshot_history(self, org_id: str, canonical_db_id: str) -> list[dict[str, Any]]:
        with db_connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT * FROM schema_snapshots
                WHERE org_id = ? AND canonical_db_id = ?
                ORDER BY version_number DESC
                """,
                (str(org_id), str(canonical_db_id)),
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]


class EmployeeSchemaInstanceManager:
    """Copy-on-write per-employee schema instances backed by immutable base snapshots."""

    def __init__(self, db_path: str | Path = DB_PATH, catalog: ImmutableSnapshotCatalog | None = None):
        self.db_path = str(db_path)
        self.catalog = catalog or ImmutableSnapshotCatalog(self.db_path)
        ensure_schema(self.db_path)

    def get_instance(self, org_id: str, user_id: int, datasource_id: str) -> dict[str, Any] | None:
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM employee_schema_instances
                WHERE org_id = ? AND user_id = ? AND datasource_id = ?
                """,
                (str(org_id), int(user_id), str(datasource_id)),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "org_id": row["org_id"],
            "user_id": int(row["user_id"]),
            "datasource_id": row["datasource_id"],
            "canonical_db_id": row["canonical_db_id"],
            "base_snapshot_id": row["base_snapshot_id"],
            "visibility_fingerprint": row["visibility_fingerprint"],
            "instance_version": int(row["instance_version"]),
            "overlay": _parse_json(row["overlay_json"], {}),
            "sync_status": row["sync_status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def bind_instance(
        self,
        *,
        org_id: str,
        user_id: int,
        datasource_id: str,
        canonical_db_id: str,
        base_snapshot_id: str,
        visibility_fingerprint: str,
    ) -> dict[str, Any]:
        """Bind or sync an employee's working instance to a published base snapshot while preserving private overlay."""
        now = _now_iso()
        existing = self.get_instance(org_id, user_id, datasource_id)
        created = existing is None
        if existing is None:
            inst_id = f"inst_{uuid4().hex[:16]}"
            with db_connect(self.db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO employee_schema_instances
                    (id, org_id, user_id, datasource_id, canonical_db_id, base_snapshot_id,
                     visibility_fingerprint, instance_version, overlay_json, sync_status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, '{}', 'synced', ?, ?)
                    """,
                    (inst_id, str(org_id), int(user_id), str(datasource_id), str(canonical_db_id), str(base_snapshot_id), str(visibility_fingerprint), now, now),
                )
        elif existing["base_snapshot_id"] != base_snapshot_id or existing["visibility_fingerprint"] != visibility_fingerprint:
            with db_connect(self.db_path) as conn:
                conn.execute(
                    """
                    UPDATE employee_schema_instances
                    SET base_snapshot_id = ?, visibility_fingerprint = ?, instance_version = instance_version + 1,
                        sync_status = 'synced', updated_at = ?
                    WHERE id = ?
                    """,
                    (str(base_snapshot_id), str(visibility_fingerprint), now, existing["id"]),
                )
        inst = self.get_instance(org_id, user_id, datasource_id)  # type: ignore[return-value]
        if inst is not None:
            inst["_created"] = created
        return inst  # type: ignore[return-value]

    def update_private_overlay(
        self,
        *,
        org_id: str,
        user_id: int,
        datasource_id: str,
        table_descriptions: dict[str, str] | None = None,
        column_descriptions: dict[str, dict[str, str]] | None = None,
        notes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Copy-on-write private overlay update; NEVER mutates shared snapshots or other employees' instances."""
        inst = self.get_instance(org_id, user_id, datasource_id)
        if inst is None:
            raise ValueError("Employee schema instance not found.")
        overlay = copy.deepcopy(inst["overlay"])
        if table_descriptions:
            td = overlay.setdefault("table_descriptions", {})
            for t, desc in table_descriptions.items():
                td[str(t)] = str(desc).strip()[:240]
        if column_descriptions:
            cd = overlay.setdefault("column_descriptions", {})
            for t, cols in column_descriptions.items():
                if isinstance(cols, dict):
                    bucket = cd.setdefault(str(t), {})
                    for c, desc in cols.items():
                        bucket[str(c)] = str(desc).strip()[:180]
        if notes:
            nb = overlay.setdefault("notes", {})
            for k, v in notes.items():
                nb[str(k)] = str(v).strip()[:500]
        now = _now_iso()
        with db_connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE employee_schema_instances
                SET overlay_json = ?, instance_version = instance_version + 1, updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(overlay), now, inst["id"]),
            )
        return self.get_instance(org_id, user_id, datasource_id)  # type: ignore[return-value]

    def materialize_schema(
        self,
        *,
        org_id: str,
        user_id: int,
        datasource_id: str,
        restrictions: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Assemble: Immutable Base Snapshot -> Permission Projection -> Employee Private Overlay."""
        inst = self.get_instance(org_id, user_id, datasource_id)
        if inst is None:
            return None
        snap = self.catalog.get_snapshot(inst["base_snapshot_id"])
        if snap is None:
            return None

        projected = project_schema_for_restrictions(snap["schema"], restrictions)
        overlay = inst.get("overlay") or {}
        tables = projected.get("tables") or {}
        sem_tables = projected.setdefault("semantic_hints", {}).setdefault("tables", {})

        for t_name, desc in (overlay.get("table_descriptions") or {}).items():
            if t_name in tables and isinstance(desc, str) and desc.strip():
                tables[t_name]["description"] = desc.strip()
                tables[t_name]["description_provenance"] = "employee_private_overlay"
                sem_tables.setdefault(t_name, {})["description"] = desc.strip()

        for t_name, col_map in (overlay.get("column_descriptions") or {}).items():
            if t_name in tables and isinstance(col_map, dict):
                t_cols = tables[t_name].get("columns") or {}
                for c_name, c_desc in col_map.items():
                    if c_name in t_cols and isinstance(c_desc, str) and c_desc.strip():
                        t_cols[c_name]["description"] = c_desc.strip()
                        t_cols[c_name]["description_provenance"] = "employee_private_overlay"
                        t_cols[c_name]["description_status"] = "enriched"

        projected["_snapshot_id"] = snap["id"]
        projected["_snapshot_version"] = snap["version_number"]
        projected["_instance_id"] = inst["id"]
        projected["_instance_version"] = inst["instance_version"]
        return projected

    def delete_employee_instances(self, user_id: int, *, datasource_id: str | None = None) -> int:
        """Delete ONLY this employee's instances; shared immutable snapshots remain untouched."""
        with db_connect(self.db_path) as conn:
            if datasource_id is not None:
                rc = conn.execute(
                    "DELETE FROM employee_schema_instances WHERE user_id = ? AND datasource_id = ?",
                    (int(user_id), str(datasource_id)),
                ).rowcount
            else:
                rc = conn.execute(
                    "DELETE FROM employee_schema_instances WHERE user_id = ?",
                    (int(user_id),),
                ).rowcount
        return int(rc or 0)


class EnterpriseSchemaService:
    """End-to-end orchestrator: Discovery -> Reuse Lookup -> Build Lease -> Parallel Builders -> Publish -> Instance."""

    def __init__(
        self,
        *,
        db_path: str | Path = DB_PATH,
        builder_version: str = ATLAS_SCHEMA_BUILDER_VERSION,
        model_version: str | None = None,
        model_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        ai_enabled: bool = True,
        max_concurrency: int | None = None,
        model_concurrency: int | None = None,
        reuse_enabled: bool = ATLAS_SCHEMA_REUSE_ENABLED,
    ):
        self.db_path = str(db_path)
        self.builder_version = builder_version
        self.model_version = model_version or OLLAMA_SCHEMA_MODEL or "default"
        self.model_fn = model_fn
        self.ai_enabled = ai_enabled
        self.max_concurrency = max_concurrency
        self.model_concurrency = model_concurrency
        self.reuse_enabled = bool(reuse_enabled)
        self.catalog = ImmutableSnapshotCatalog(self.db_path)
        self.leases = SchemaBuildCoordinator(self.db_path)
        self.instances = EmployeeSchemaInstanceManager(self.db_path, self.catalog)

    def resolve_or_build_schema(
        self,
        *,
        org_id: str,
        user_id: int,
        datasource_id: str,
        canonical_db_id: str,
        verified_identity: bool,
        physical_schema: dict[str, Any],
        restrictions: dict[str, Any] | None = None,
        verified_business_hints: dict[str, dict[str, Any]] | None = None,
        force_rebuild: bool = False,
    ) -> dict[str, Any]:
        """Resolve a permission-aware employee schema instance via reuse or parallel table build.

        Always emits structured observability events:
          - CACHE_HIT / CACHE_MISS / CACHE_REJECTED
          - SNAPSHOT_REUSED / SNAPSHOT_BUILD_STARTED
          - EMPLOYEE_INSTANCE_CREATED
        Never logs credentials, secrets, tokens, or document contents.
        """
        started = time.perf_counter()
        events: list[dict[str, Any]] = []
        projected_physical = project_schema_for_restrictions(physical_schema, restrictions)
        structural_fp = compute_canonical_structural_fingerprint(projected_physical)
        visibility_fp = compute_visibility_fingerprint(projected_physical, restrictions)

        # If database identity cannot be verified, disable cross-user reuse by isolating canonical_db_id to user
        can_reuse = bool(self.reuse_enabled and verified_identity and org_id and canonical_db_id)
        effective_org = str(org_id or f"user_{user_id}")
        effective_canonical = str(canonical_db_id) if can_reuse else f"private_{user_id}_{datasource_id}"

        compat_fields = {
            "org_id": effective_org,
            "user_id": int(user_id),
            "datasource_id": str(datasource_id),
            "canonical_db_id": effective_canonical,
            "verified_identity": bool(verified_identity),
            "structural_fingerprint": structural_fp,
            "visibility_fingerprint": visibility_fp,
            "builder_version": self.builder_version,
            "model_version": self.model_version,
        }

        def _record_event(name: str, **extra: Any) -> None:
            events.append(_emit_reuse_event(name, **compat_fields, **extra))

        def _bind_and_return_reused(
            snap: dict[str, Any],
            *,
            projected_from_superset: bool = False,
            waited_on_lease: bool = False,
        ) -> dict[str, Any]:
            _record_event(
                "CACHE_HIT",
                snapshot_id=snap["id"],
                snapshot_version=snap["version_number"],
                projected_from_superset=projected_from_superset,
                waited_on_lease=waited_on_lease,
            )
            inst = self.instances.bind_instance(
                org_id=effective_org,
                user_id=user_id,
                datasource_id=datasource_id,
                canonical_db_id=effective_canonical,
                base_snapshot_id=snap["id"],
                visibility_fingerprint=visibility_fp,
            )
            if inst.get("_created"):
                _record_event(
                    "EMPLOYEE_INSTANCE_CREATED",
                    instance_id=inst["id"],
                    snapshot_id=snap["id"],
                    snapshot_version=snap["version_number"],
                )
            materialized = self.instances.materialize_schema(
                org_id=effective_org,
                user_id=user_id,
                datasource_id=datasource_id,
                restrictions=restrictions,
            )
            _record_event(
                "SNAPSHOT_REUSED",
                snapshot_id=snap["id"],
                snapshot_version=snap["version_number"],
                instance_id=inst["id"],
                projected_from_superset=projected_from_superset,
                waited_on_lease=waited_on_lease,
                model_calls=0,
                table_builder_invocations=0,
            )
            out: dict[str, Any] = {
                "schema": materialized,
                "reused": True,
                "snapshot_id": snap["id"],
                "snapshot_version": snap["version_number"],
                "build_id": None,
                "instance_id": inst["id"],
                "instance_created": bool(inst.get("_created")),
                "cache_decision": "SNAPSHOT_REUSED",
                "cache_events": [e["event"] for e in events],
                "compatibility_fields": dict(compat_fields),
                "model_calls": 0,
                "table_builder_invocations": 0,
                "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "validation": snap["validation"],
            }
            if projected_from_superset:
                out["projected_from_superset"] = True
            if waited_on_lease:
                out["waited_on_lease"] = True
            return out

        # 1. Reuse lookup (exact match or safe permission-filtered superset projection)
        if not can_reuse:
            reject_reasons: list[str] = []
            if not self.reuse_enabled:
                reject_reasons.append("reuse_disabled")
            if not verified_identity:
                reject_reasons.append("unverified_database_identity")
            if not org_id:
                reject_reasons.append("missing_org_id")
            if not canonical_db_id:
                reject_reasons.append("missing_canonical_db_id")
            _record_event(
                "CACHE_REJECTED",
                reason=",".join(reject_reasons) or "reuse_not_permitted",
                differing_fields=reject_reasons,
            )
        elif force_rebuild:
            _record_event(
                "CACHE_REJECTED",
                reason="force_rebuild_requested",
                differing_fields=["force_rebuild"],
            )
        else:
            snap = self.catalog.find_compatible_snapshot(
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                structural_fingerprint=structural_fp,
                visibility_fingerprint=visibility_fp,
                builder_version=self.builder_version,
                model_version=self.model_version,
            )
            if snap is not None:
                return _bind_and_return_reused(snap)

            # Check if a broader published snapshot for the same canonical DB covers all visible tables
            visible_names = set((projected_physical.get("tables") or {}).keys())
            superset = self.catalog.find_superset_snapshot_for_projection(
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                visible_table_names=visible_names,
                builder_version=self.builder_version,
                model_version=self.model_version,
            )
            if superset is not None:
                projected_superset = project_schema_for_restrictions(superset["schema"], restrictions)
                if compute_canonical_structural_fingerprint(projected_superset) == structural_fp:
                    return _bind_and_return_reused(superset, projected_from_superset=True)
                _record_event(
                    "CACHE_REJECTED",
                    reason="superset_structural_fingerprint_mismatch",
                    differing_fields=["structural_fingerprint"],
                    candidate_snapshot_id=superset["id"],
                )
            else:
                diag = self.catalog.diagnose_snapshot_mismatch(
                    org_id=effective_org,
                    canonical_db_id=effective_canonical,
                    structural_fingerprint=structural_fp,
                    visibility_fingerprint=visibility_fp,
                    builder_version=self.builder_version,
                    model_version=self.model_version,
                )
                _record_event(
                    "CACHE_MISS",
                    reason=diag["reason"],
                    differing_fields=diag["differing_fields"],
                    candidate_snapshot_id=diag.get("candidate_snapshot_id"),
                )

        # 2. Acquire DB-backed distributed build lease to deduplicate concurrent builds
        lkey = build_lease_key(
            effective_org, effective_canonical, structural_fp, visibility_fp, self.builder_version, self.model_version
        )
        owner_id = f"worker_{uuid4().hex[:12]}"
        acquired = self.leases.acquire_lease(lkey, owner_id)

        if not acquired:
            # Wait for leader build to finish and reuse its published snapshot!
            self.leases.wait_for_release(lkey, timeout_seconds=30.0)
            snap = self.catalog.find_compatible_snapshot(
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                structural_fingerprint=structural_fp,
                visibility_fingerprint=visibility_fp,
                builder_version=self.builder_version,
                model_version=self.model_version,
            )
            if snap is not None:
                return _bind_and_return_reused(snap, waited_on_lease=True)
            # Leader failed or timed out; acquire takeover lease
            acquired = self.leases.acquire_lease(lkey, owner_id)

        try:
            # Double-check after acquiring lease (in case leader published right before we acquired)
            if can_reuse and not force_rebuild:
                snap = self.catalog.find_compatible_snapshot(
                    org_id=effective_org,
                    canonical_db_id=effective_canonical,
                    structural_fingerprint=structural_fp,
                    visibility_fingerprint=visibility_fp,
                    builder_version=self.builder_version,
                    model_version=self.model_version,
                )
                if snap is not None:
                    return _bind_and_return_reused(snap, waited_on_lease=True)

            # 3. Create building snapshot + run independent parallel table builders
            prior = None if force_rebuild else self.catalog.get_latest_published(effective_org, effective_canonical)
            snap_id = self.catalog.create_building_snapshot(
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                dialect=str(projected_physical.get("dialect") or "sql"),
                structural_fingerprint=structural_fp,
                visibility_fingerprint=visibility_fp,
                builder_version=self.builder_version,
                model_version=self.model_version,
                provenance={"reused_prior_snapshot_id": prior["id"] if prior else None},
            )
            _record_event(
                "SNAPSHOT_BUILD_STARTED",
                build_id=snap_id,
                snapshot_id=snap_id,
                prior_snapshot_id=prior["id"] if prior else None,
                table_count=len(projected_physical.get("tables") or {}),
            )

            builder_kwargs: dict[str, Any] = {
                "model": self.model_version,
                "model_fn": self.model_fn,
                "ai_enabled": self.ai_enabled,
                "db_path": self.db_path,
            }
            if self.max_concurrency is not None:
                builder_kwargs["max_concurrency"] = self.max_concurrency
            if self.model_concurrency is not None:
                builder_kwargs["model_concurrency"] = self.model_concurrency

            builder = ParallelTableSchemaBuilder(**builder_kwargs)
            table_results = builder.build_all_tables(
                projected_physical,
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                snapshot_id=snap_id,
                prior_schema=prior["schema"] if prior else None,
                verified_business_hints=verified_business_hints,
            )

            assembled = DatasourceSchemaAssembler.assemble(
                org_id=effective_org,
                canonical_db_id=effective_canonical,
                physical_schema=projected_physical,
                table_results=table_results,
                restrictions=restrictions,
                total_started=started,
            )
            table_builder_invocations = sum(1 for tr in table_results if tr.status != "reused")

            if assembled.is_complete:
                published = self.catalog.publish_snapshot(
                    snap_id,
                    schema_dict=assembled.schema,
                    structural_fingerprint=assembled.structural_fingerprint,
                    visibility_fingerprint=assembled.visibility_fingerprint,
                    validation_report=assembled.validation_report,
                    is_restricted=bool(restrictions),
                )
                inst = self.instances.bind_instance(
                    org_id=effective_org,
                    user_id=user_id,
                    datasource_id=datasource_id,
                    canonical_db_id=effective_canonical,
                    base_snapshot_id=published["id"],
                    visibility_fingerprint=assembled.visibility_fingerprint,
                )
                if inst.get("_created"):
                    _record_event(
                        "EMPLOYEE_INSTANCE_CREATED",
                        instance_id=inst["id"],
                        snapshot_id=published["id"],
                        snapshot_version=published["version_number"],
                    )
                materialized = self.instances.materialize_schema(
                    org_id=effective_org,
                    user_id=user_id,
                    datasource_id=datasource_id,
                    restrictions=restrictions,
                )
                return {
                    "schema": materialized,
                    "reused": False,
                    "snapshot_id": published["id"],
                    "snapshot_version": published["version_number"],
                    "build_id": snap_id,
                    "instance_id": inst["id"],
                    "instance_created": bool(inst.get("_created")),
                    "cache_decision": "SNAPSHOT_BUILD_STARTED",
                    "cache_events": [e["event"] for e in events],
                    "compatibility_fields": dict(compat_fields),
                    "model_calls": assembled.model_calls,
                    "table_builder_invocations": table_builder_invocations,
                    "reused_table_count": assembled.reused_table_count,
                    "duration_ms": round(assembled.total_duration_ms, 2),
                    "validation": assembled.validation_report,
                }
            else:
                # Partial/failed build: mark snapshot failed (NEVER publish incomplete snapshot as validated!)
                self.catalog.mark_snapshot_failed(snap_id, assembled.validation_report)
                return {
                    "schema": assembled.schema,
                    "reused": False,
                    "partial": True,
                    "snapshot_id": snap_id,
                    "snapshot_version": None,
                    "build_id": snap_id,
                    "instance_id": None,
                    "instance_created": False,
                    "cache_decision": "SNAPSHOT_BUILD_FAILED",
                    "cache_events": [e["event"] for e in events],
                    "compatibility_fields": dict(compat_fields),
                    "model_calls": assembled.model_calls,
                    "table_builder_invocations": table_builder_invocations,
                    "reused_table_count": assembled.reused_table_count,
                    "failed_tables": assembled.failed_tables,
                    "duration_ms": round(assembled.total_duration_ms, 2),
                    "validation": assembled.validation_report,
                }
        finally:
            if acquired:
                self.leases.release_lease(lkey, owner_id)

    def find_reusable_file_snapshot(
        self,
        *,
        org_id: str | None,
        canonical_file_id: str | None,
        restrictions: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Fast pre-parse cache lookup for an immutable published Excel/CSV snapshot.

        Checked BEFORE parsing file bytes into pandas DataFrames or invoking schema builders.
        Requires exact match on `(org_id, canonical_file_id, builder_version, model_version)`
        and `status = 'published'`. Never crosses organization boundaries.
        """
        if not self.reuse_enabled or not org_id or not canonical_file_id:
            return None
        with db_connect(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT * FROM schema_snapshots
                WHERE org_id = ?
                  AND canonical_db_id = ?
                  AND builder_version = ?
                  AND model_version = ?
                  AND status = 'published'
                ORDER BY version_number DESC
                LIMIT 1
                """,
                (str(org_id), str(canonical_file_id), str(self.builder_version), str(self.model_version)),
            ).fetchone()
        if row is None:
            return None
        return self.catalog._row_to_dict(row)

    def resolve_or_build_file_schema(
        self,
        *,
        org_id: str,
        user_id: int,
        datasource_id: str,
        canonical_file_id: str,
        verified_identity: bool,
        file_ext: str,
        file_hash: str,
        parser_version: str,
        physical_schema_fn: Callable[[], dict[str, Any]],
        restrictions: dict[str, Any] | None = None,
        force_rebuild: bool = False,
    ) -> dict[str, Any]:
        """Resolve an Excel/CSV datasource schema via pre-parse snapshot lookup or parallel sheet build.

        - Checks the immutable snapshot catalog BEFORE invoking `physical_schema_fn()` (so a cache hit
          skips pandas parsing, DataFrame inspection, table builders, and LLM calls completely).
        - On cache miss, invokes `physical_schema_fn()` once and delegates to `resolve_or_build_schema()`
          using the exact same DB-backed build leases, parallel table builders, and employee instances.
        """
        started = time.perf_counter()
        events: list[dict[str, Any]] = []
        can_reuse = bool(self.reuse_enabled and verified_identity and org_id and canonical_file_id)

        if can_reuse and not force_rebuild:
            snap = self.find_reusable_file_snapshot(
                org_id=org_id,
                canonical_file_id=canonical_file_id,
                restrictions=restrictions,
            )
            if snap is not None:
                projected_snap = project_schema_for_restrictions(snap["schema"], restrictions)
                vis_fp = compute_visibility_fingerprint(projected_snap, restrictions)
                compat = {
                    "org_id": str(org_id),
                    "user_id": int(user_id),
                    "datasource_id": str(datasource_id),
                    "canonical_db_id": str(canonical_file_id),
                    "verified_identity": True,
                    "file_ext": str(file_ext),
                    "file_hash_prefix": str(file_hash)[:16],
                    "parser_version": str(parser_version),
                    "structural_fingerprint": snap["structural_fingerprint"],
                    "visibility_fingerprint": vis_fp,
                    "builder_version": self.builder_version,
                    "model_version": self.model_version,
                }
                events.append(_emit_reuse_event(
                    "CACHE_HIT",
                    **compat,
                    snapshot_id=snap["id"],
                    snapshot_version=snap["version_number"],
                    pre_parse_hit=True,
                ))
                inst = self.instances.bind_instance(
                    org_id=str(org_id),
                    user_id=user_id,
                    datasource_id=datasource_id,
                    canonical_db_id=str(canonical_file_id),
                    base_snapshot_id=snap["id"],
                    visibility_fingerprint=vis_fp,
                )
                if inst.get("_created"):
                    events.append(_emit_reuse_event(
                        "EMPLOYEE_INSTANCE_CREATED",
                        **compat,
                        instance_id=inst["id"],
                        snapshot_id=snap["id"],
                        snapshot_version=snap["version_number"],
                    ))
                materialized = self.instances.materialize_schema(
                    org_id=str(org_id),
                    user_id=user_id,
                    datasource_id=datasource_id,
                    restrictions=restrictions,
                )
                events.append(_emit_reuse_event(
                    "SNAPSHOT_REUSED",
                    **compat,
                    snapshot_id=snap["id"],
                    snapshot_version=snap["version_number"],
                    instance_id=inst["id"],
                    pre_parse_hit=True,
                    parse_invocations=0,
                    model_calls=0,
                    table_builder_invocations=0,
                ))
                return {
                    "schema": materialized,
                    "reused": True,
                    "pre_parse_hit": True,
                    "snapshot_id": snap["id"],
                    "snapshot_version": snap["version_number"],
                    "build_id": None,
                    "instance_id": inst["id"],
                    "instance_created": bool(inst.get("_created")),
                    "cache_decision": "SNAPSHOT_REUSED",
                    "cache_events": [e["event"] for e in events],
                    "compatibility_fields": compat,
                    "parse_invocations": 0,
                    "model_calls": 0,
                    "table_builder_invocations": 0,
                    "duration_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    "validation": snap["validation"],
                }

        # Cache miss or forced rebuild: parse/inspect file into normalized sheet-as-table physical schema
        physical = physical_schema_fn()
        res = self.resolve_or_build_schema(
            org_id=org_id,
            user_id=user_id,
            datasource_id=datasource_id,
            canonical_db_id=canonical_file_id,
            verified_identity=verified_identity,
            physical_schema=physical,
            restrictions=restrictions,
            force_rebuild=force_rebuild,
        )
        res["pre_parse_hit"] = False
        res["parse_invocations"] = 1
        return res


def build_file_physical_schema(
    sheets_by_sheet_name: dict[str, Any],
    *,
    file_ext: str,
    file_hash: str,
    parser_version: str = "1.0.0",
) -> dict[str, Any]:
    """Convert parsed Excel/CSV DataFrames into a normalized, path-free canonical physical schema.

    - Keys `tables` by normalized sheet name (never by employee filename or random upload UUID).
    - Excludes local file paths, mtime, upload IDs, and raw sample rows from the shared snapshot.
    """
    from metadata.schema_inspector import inspect_dataframe

    ext = str(file_ext or "").strip().lower()
    dialect = "csv" if ext == ".csv" else "excel"
    tables: dict[str, Any] = {}
    for sheet_name in sorted(sheets_by_sheet_name.keys()):
        df = sheets_by_sheet_name[sheet_name]
        inspected = inspect_dataframe(df, source_name=sheet_name, sample_size=0)
        cols: dict[str, dict[str, Any]] = {}
        for col_name, info in (inspected.get("columns") or {}).items():
            if isinstance(info, dict):
                cols[str(col_name)] = {
                    "type": str(info.get("type", "")),
                    "inferred_type": str(info.get("inferred_type", info.get("type", ""))),
                    "nullable": bool(info.get("nullable", True)),
                    "primary_key": False,
                }
            else:
                cols[str(col_name)] = {
                    "type": str(info),
                    "inferred_type": str(info),
                    "nullable": True,
                    "primary_key": False,
                }
        tables[str(sheet_name)] = {
            "sheet": str(sheet_name),
            "row_count": int(inspected.get("row_count", 0)),
            "columns": cols,
            "primary_keys": [],
        }
    return {
        "dialect": dialect,
        "source_type": "file",
        "file_ext": ext,
        "file_hash": str(file_hash),
        "parser_version": str(parser_version),
        "tables": tables,
        "relationships": [],
    }


def materialize_file_schema_for_workspace(
    materialized_file_schema: dict[str, Any],
    *,
    filename: str,
    local_file_path: Path | None = None,
    local_sheets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Adapt an employee's materialized file schema instance to Atlas's `schema['excel']` contract.

    Preserves exact frontend Schema Explorer shape (`source`, `sheet`, `row_count`, `columns`,
    `description`, `semantic_hints.tables`, `semantic_hints.columns`, `sample_rows`) using the
    employee's own local workspace keys (`f"{filename}::{sheet_name}"`).
    """
    from metadata.schema_inspector import make_json_safe

    excel_map: dict[str, Any] = {}
    tables = materialized_file_schema.get("tables") or {}
    file_stat = local_file_path.stat() if (local_file_path and local_file_path.is_file()) else None

    for sheet_name, t_meta in tables.items():
        if not isinstance(t_meta, dict):
            continue
        workspace_key = f"{filename}::{sheet_name}"
        cols_out: dict[str, Any] = {}
        col_hints: dict[str, str] = {}
        for col_name, c_meta in (t_meta.get("columns") or {}).items():
            c_dict = dict(c_meta) if isinstance(c_meta, dict) else {"type": str(c_meta)}
            cols_out[col_name] = c_dict
            if isinstance(c_dict.get("description"), str) and c_dict["description"].strip():
                col_hints[col_name] = c_dict["description"].strip()

        sheet_entry: dict[str, Any] = {
            "source": workspace_key,
            "sheet": str(sheet_name),
            "row_count": int(t_meta.get("row_count", 0)),
            "columns": cols_out,
        }
        if local_file_path is not None:
            sheet_entry["path"] = str(local_file_path.resolve())
        if file_stat is not None:
            sheet_entry["mtime_ns"] = file_stat.st_mtime_ns
            sheet_entry["size"] = file_stat.st_size
        if isinstance(t_meta.get("description"), str) and t_meta["description"].strip():
            sheet_entry["description"] = t_meta["description"].strip()

        # Preserve preview sample_rows when local DataFrame is already loaded in memory
        if isinstance(local_sheets, dict) and workspace_key in local_sheets:
            df = local_sheets[workspace_key]
            try:
                sheet_entry["sample_rows"] = make_json_safe(df.head(2).to_dict(orient="records"))
            except Exception:
                sheet_entry["sample_rows"] = []
        else:
            sheet_entry["sample_rows"] = []

        hints_tables: dict[str, Any] = {}
        if sheet_entry.get("description"):
            hints_tables[workspace_key] = {"description": sheet_entry["description"]}
        if hints_tables or col_hints:
            sheet_entry["semantic_hints"] = {
                "tables": hints_tables,
                "columns": col_hints,
            }
        excel_map[workspace_key] = sheet_entry

    return {"sql": {"databases": {}}, "excel": excel_map}
