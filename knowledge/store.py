"""Persistent datasource-specific knowledge store, encrypted doc storage, and audit log."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any
from uuid import uuid4

from config import DB_PATH
from db.engine import connect as db_connect, ensure_schema
from email_service.crypto import decrypt_bytes, encrypt_bytes

_SENSITIVE_KEY_RE = re.compile(r"(password|secret|token|api_key|apikey|credential|authorization)", re.I)

_ACTIVE_MATCH_STATUSES = frozenset({"MATCHED", "PARTIALLY_MATCHED"})
_ACTIVE_DOC_STATUSES = frozenset({"ready", "partially_matched"})


class KnowledgeStoreError(Exception):
    """User-safe error raised by KnowledgeStore operations."""


def compute_schema_fingerprint(db_schema: dict | None) -> str:
    """Stable structural hash of live table/column/FK structure for drift detection.

    Deliberately ignores cosmetic dialect type-string formatting differences
    (e.g. 'INTEGER' vs 'int', 'DECIMAL(18, 2)' vs 'decimal(18,2)', or COLLATE
    clauses) so introspection backend optimizations never trigger false-positive
    revalidation warnings when the actual schema structure has not changed.
    """
    if not isinstance(db_schema, dict):
        return ""
    tables = db_schema.get("tables") or {}
    canonical_tables = {}
    for tname in sorted(tables):
        tinfo = tables[tname] or {}
        cols = tinfo.get("columns") or {}
        canonical_tables[str(tname).lower()] = sorted(str(cname).lower() for cname in cols.keys())
    rels = sorted(
        (
            str(r.get("from_table") or "").lower(),
            tuple(str(c).lower() for c in (r.get("from_columns") or [])),
            str(r.get("to_table") or "").lower(),
            tuple(str(c).lower() for c in (r.get("to_columns") or [])),
        )
        for r in (db_schema.get("relationships") or [])
        if isinstance(r, dict)
    )
    payload = json.dumps({"tables": canonical_tables, "relationships": rels}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _sanitize_audit_details(details: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(details, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in details.items():
        if _SENSITIVE_KEY_RE.search(str(k)):
            clean[str(k)] = "[REDACTED]"
        elif isinstance(v, dict):
            clean[str(k)] = _sanitize_audit_details(v)
        elif isinstance(v, list):
            clean[str(k)] = [_sanitize_audit_details(i) if isinstance(i, dict) else i for i in v[:50]]
        else:
            clean[str(k)] = v
    return clean


def _norm_text(value: str) -> str:
    return " ".join((value or "").strip().lower().split())


def _storage_root(override: str | Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    return Path(os.getenv("ATLAS_KNOWLEDGE_STORAGE_DIR", "data/knowledge_docs"))


class KnowledgeStore:
    """SQLite-backed per-tenant, per-datasource knowledge & audit store."""

    def __init__(
        self,
        db_path: str | Path = DB_PATH,
        storage_dir: str | Path | None = None,
    ):
        self.db_path = str(db_path)
        self.storage_dir = _storage_root(storage_dir)
        self._lock = threading.RLock()
        self._active_cache: dict[tuple[int, str], dict | None] = {}
        self._create_tables()
        self._cleanup_stale_rejected_rows()

    def _connect(self):
        return db_connect(self.db_path)

    def _create_tables(self) -> None:
        ensure_schema(self.db_path)

    def _cleanup_stale_rejected_rows(self) -> None:
        """Remove any previously retained unaccepted rejected/unverifiable rows or fully deleted tombstones."""
        with self._connect() as conn:
            bad_rows = conn.execute(
                """
                SELECT id, user_id, datasource_id, stored_filename
                FROM datasource_documents
                WHERE (last_valid_version = 0 AND status IN ('rejected', 'needs_review', 'failed'))
                   OR (match_status IN ('MISMATCHED', 'UNVERIFIABLE') AND last_valid_version = 0)
                   OR (source_removed = 1 AND knowledge_deleted = 1)
                """
            ).fetchall()
            for row in bad_rows:
                if row["stored_filename"]:
                    self.delete_encrypted_file(row["user_id"], row["datasource_id"], row["stored_filename"])
                conn.execute("DELETE FROM datasource_knowledge_versions WHERE document_id = ?", (row["id"],))
                conn.execute("DELETE FROM datasource_documents WHERE id = ?", (row["id"],))

    def _invalidate_cache(self, user_id: int, datasource_id: str) -> None:
        with self._lock:
            self._active_cache.pop((int(user_id), str(datasource_id)), None)
        from knowledge.retrieval import clear_retrieval_cache
        clear_retrieval_cache(user_id=int(user_id), datasource_id=str(datasource_id))

    # ------------------------------------------------------------------
    # Encrypted file storage (server-generated filenames, outside public dirs)
    # ------------------------------------------------------------------

    def _doc_dir(self, user_id: int, datasource_id: str) -> Path:
        safe_ds = re.sub(r"[^a-zA-Z0-9_-]", "_", str(datasource_id))[:64] or "ds"
        d = self.storage_dir / str(int(user_id)) / safe_ds
        d.mkdir(parents=True, exist_ok=True)
        return d

    def store_encrypted_file(self, user_id: int, datasource_id: str, raw_bytes: bytes) -> str:
        """Encrypt and save uploaded file bytes under a server-generated UUID filename."""
        stored_name = f"{uuid4().hex}.enc"
        dest = self._doc_dir(user_id, datasource_id) / stored_name
        encrypted = encrypt_bytes(raw_bytes)
        dest.write_bytes(encrypted)
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
        return stored_name

    def read_encrypted_file(self, user_id: int, datasource_id: str, stored_filename: str) -> bytes:
        if Path(stored_filename).name != stored_filename:
            raise KnowledgeStoreError("Invalid stored document reference.")
        path = self._doc_dir(user_id, datasource_id) / stored_filename
        if not path.is_file():
            raise KnowledgeStoreError("Stored source document is no longer available on disk.")
        return decrypt_bytes(path.read_bytes())

    def delete_encrypted_file(self, user_id: int, datasource_id: str, stored_filename: str) -> bool:
        if not stored_filename or Path(stored_filename).name != stored_filename:
            return False
        path = self._doc_dir(user_id, datasource_id) / stored_filename
        if path.is_file():
            path.unlink(missing_ok=True)
            return True
        return False

    # ------------------------------------------------------------------
    # Audit logging
    # ------------------------------------------------------------------

    def record_audit(
        self,
        user_id: int | None,
        event_type: str,
        outcome: str,
        *,
        datasource_id: str = "",
        document_id: str = "",
        details: dict[str, Any] | None = None,
    ) -> None:
        safe = _sanitize_audit_details(details)
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO security_audit_log
                (user_id, event_type, datasource_id, document_id, outcome, details_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, event_type, str(datasource_id or ""), str(document_id or ""), outcome, json.dumps(safe), now),
            )

    def list_audit_logs(self, user_id: int, limit: int = 100) -> list[dict]:
        limit = max(1, min(500, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, event_type, datasource_id, document_id, outcome, details_json, created_at "
                "FROM security_audit_log WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (int(user_id), limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "event_type": r["event_type"],
                "datasource_id": r["datasource_id"],
                "document_id": r["document_id"],
                "outcome": r["outcome"],
                "details": json.loads(r["details_json"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    def list_recent_rejections(self, user_id: int, datasource_id: str, limit: int = 10) -> list[dict]:
        """Return minimal rejection history (filename, match_status, reason, timestamp) without any doc content."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, event_type, outcome, details_json, created_at
                FROM security_audit_log
                WHERE user_id = ? AND datasource_id = ?
                  AND event_type IN ('document_rejected', 'document_upload', 'document_replace')
                  AND outcome IN ('rejected_mismatched', 'rejected_unverifiable', 'rejected_validation', 'rejected_partial_discarded', 'rejected_oversized')
                ORDER BY id DESC LIMIT ?
                """,
                (int(user_id), str(datasource_id), max(1, min(50, int(limit)))),
            ).fetchall()
        out = []
        for r in rows:
            details = json.loads(r["details_json"] or "{}")
            out.append({
                "id": r["id"],
                "filename": details.get("filename", "Unknown file"),
                "match_status": details.get("match_status") or ("MISMATCHED" if "mismatched" in r["outcome"] else "UNVERIFIABLE" if "unverifiable" in r["outcome"] else "REJECTED"),
                "outcome": r["outcome"],
                "reason": details.get("reason", "Document was rejected."),
                "created_at": r["created_at"],
            })
        return out

    # ------------------------------------------------------------------
    # Document & version persistence (accepted & pending-confirmation ONLY)
    # ------------------------------------------------------------------

    def find_document_by_hash(self, user_id: int, datasource_id: str, file_hash: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM datasource_documents "
                "WHERE user_id = ? AND datasource_id = ? AND file_hash = ? "
                "AND knowledge_deleted = 0 AND status IN ('ready', 'partially_matched') "
                "ORDER BY updated_at DESC LIMIT 1",
                (int(user_id), str(datasource_id), file_hash),
            ).fetchone()
        return self._doc_dict(row) if row else None

    def find_reusable_validated_extraction(
        self,
        *,
        org_id: str | None,
        canonical_db_id: str | None,
        file_hash: str,
        schema_fingerprint: str,
        extraction_version: str,
        enrichment_version: str = "",
    ) -> dict | None:
        """Look up an already-validated extraction within the SAME org + physical DB by content hash.

        - Strictly scoped to `(org_id, canonical_db_id, file_hash, schema_fingerprint)` + processing versions.
        - Never matches by filename or upload ID.
        - Never crosses organization boundaries.
        - Only usable when the calling employee independently uploads identical content bytes
          (proving possession of the exact SHA-256 content) or when org-approved.
        """
        if not org_id or not canonical_db_id or not file_hash or not schema_fingerprint:
            return None
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT kv.document_id, kv.version_number, kv.file_hash, kv.schema_fingerprint,
                       kv.match_status, kv.extracted_json, kv.relationships_json, kv.summary_json,
                       d.match_score, d.match_report_json, d.knowledge_scope
                FROM datasource_knowledge_versions kv
                JOIN datasource_documents d ON d.id = kv.document_id
                WHERE d.org_id = ?
                  AND d.canonical_db_id = ?
                  AND kv.file_hash = ?
                  AND kv.schema_fingerprint = ?
                  AND kv.is_active = 1
                  AND d.knowledge_deleted = 0
                  AND kv.match_status IN ('MATCHED', 'PARTIALLY_MATCHED')
                ORDER BY kv.created_at DESC
                LIMIT 5
                """,
                (str(org_id), str(canonical_db_id), str(file_hash), str(schema_fingerprint)),
            ).fetchall()
        for row in rows:
            summary = json.loads(row["summary_json"] or "{}")
            if summary.get("extraction_version") != extraction_version:
                continue
            if enrichment_version and summary.get("enrichment_version") != enrichment_version:
                continue
            return {
                "source_document_id": row["document_id"],
                "file_hash": row["file_hash"],
                "schema_fingerprint": row["schema_fingerprint"],
                "match_status": row["match_status"],
                "match_score": float(row["match_score"] or 0.0),
                "match_report": json.loads(row["match_report_json"] or "{}"),
                "extracted": json.loads(row["extracted_json"] or "{}"),
                "relationships": json.loads(row["relationships_json"] or "[]"),
                "summary": summary,
                "knowledge_scope": row["knowledge_scope"] or "private",
            }
        return None

    def get_document(self, user_id: int, datasource_id: str, document_id: str) -> dict:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM datasource_documents WHERE id = ? AND user_id = ? AND datasource_id = ?",
                (str(document_id), int(user_id), str(datasource_id)),
            ).fetchone()
            if row is None:
                raise KnowledgeStoreError("Document not found for this datasource.")
            active_ver = conn.execute(
                "SELECT version_number, summary_json, is_active FROM datasource_knowledge_versions "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ? AND is_active = 1 LIMIT 1",
                (int(user_id), str(datasource_id), str(document_id)),
            ).fetchone()
            ak = conn.execute(
                "SELECT knowledge_version, stale FROM datasource_active_knowledge WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            ).fetchone()
        return self._doc_dict(row, active_ver=active_ver, active_knowledge=ak)

    def list_documents(self, user_id: int, datasource_id: str) -> list[dict]:
        """Return ONLY accepted / pending-confirmation documents (never rejected or dead tombstones)."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM datasource_documents
                WHERE user_id = ? AND datasource_id = ?
                  AND status IN ('ready', 'partially_matched')
                  AND NOT (source_removed = 1 AND knowledge_deleted = 1)
                ORDER BY created_at DESC
                """,
                (int(user_id), str(datasource_id)),
            ).fetchall()
            versions_by_doc: dict[str, sqlite3.Row] = {}
            vrows = conn.execute(
                "SELECT document_id, version_number, summary_json, match_status, status, is_active, created_at "
                "FROM datasource_knowledge_versions "
                "WHERE user_id = ? AND datasource_id = ? AND is_active = 1",
                (int(user_id), str(datasource_id)),
            ).fetchall()
            for vr in vrows:
                versions_by_doc[vr["document_id"]] = vr
            ak = conn.execute(
                "SELECT knowledge_version, stale FROM datasource_active_knowledge WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            ).fetchone()
        return [
            self._doc_dict(r, active_ver=versions_by_doc.get(r["id"]), active_knowledge=ak)
            for r in rows
        ]

    def get_document_knowledge_detail(
        self,
        user_id: int,
        datasource_id: str,
        document_id: str,
        *,
        database_name: str = "",
        datasource_label: str = "",
    ) -> dict:
        doc = self.get_document(user_id, datasource_id, document_id)
        with self._connect() as conn:
            versions = conn.execute(
                "SELECT id, version_number, file_hash, target_fingerprint, schema_fingerprint, "
                "match_status, status, is_active, extracted_json, relationships_json, summary_json, created_at "
                "FROM datasource_knowledge_versions "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ? "
                "ORDER BY version_number DESC",
                (int(user_id), str(datasource_id), str(document_id)),
            ).fetchall()
        active = next((v for v in versions if v["is_active"]), versions[0] if versions else None)
        ak = self.get_active_knowledge(user_id, datasource_id)
        doc_conflicts = [
            c for c in ((ak or {}).get("conflicts") or [])
            if (c.get("existing", {}).get("provenance") or {}).get("document_id") == document_id
            or (c.get("conflicting", {}).get("provenance") or {}).get("document_id") == document_id
        ]
        return {
            "datasource_id": str(datasource_id),
            "datasource_label": datasource_label,
            "database_name": database_name,
            "knowledge_version": int((ak or {}).get("knowledge_version") or 0),
            "document": doc,
            "extracted": json.loads(active["extracted_json"] or "{}") if active else {},
            "relationships": json.loads(active["relationships_json"] or "[]") if active else [],
            "summary": json.loads(active["summary_json"] or "{}") if active else {},
            "conflicts": doc_conflicts,
            "versions": [
                {
                    "version_number": v["version_number"],
                    "file_hash": v["file_hash"],
                    "match_status": v["match_status"],
                    "status": v["status"],
                    "is_active": bool(v["is_active"]),
                    "summary": json.loads(v["summary_json"] or "{}"),
                    "created_at": v["created_at"],
                }
                for v in versions
            ],
        }

    def save_validated_document(
        self,
        user_id: int,
        datasource_id: str,
        *,
        original_filename: str,
        stored_filename: str,
        file_ext: str,
        file_size: int,
        file_hash: str,
        target_fingerprint: str,
        schema_fingerprint: str,
        match_status: str,
        match_score: float,
        match_report: dict,
        extracted: dict,
        relationships: list[dict],
        summary: dict,
        activate_immediately: bool,
        replace_document_id: str | None = None,
        org_id: str | None = None,
        canonical_db_id: str | None = None,
    ) -> tuple[dict, dict | None]:
        """Transactionally create or replace a validated document (MATCHED or PARTIALLY_MATCHED).

        If activate_immediately is False (e.g. PARTIALLY_MATCHED awaiting user confirmation),
        the version is stored with is_active=0 and does NOT enter active knowledge until confirmed.
        """
        if match_status not in _ACTIVE_MATCH_STATUSES:
            raise KnowledgeStoreError("Only MATCHED or PARTIALLY_MATCHED documents may be stored.")

        now = datetime.now().isoformat()
        ver_id = str(uuid4())
        doc_status = "ready" if match_status == "MATCHED" else "partially_matched"

        with self._connect() as conn:
            if replace_document_id:
                existing = conn.execute(
                    "SELECT * FROM datasource_documents WHERE id = ? AND user_id = ? AND datasource_id = ?",
                    (str(replace_document_id), int(user_id), str(datasource_id)),
                ).fetchone()
                if existing is None:
                    raise KnowledgeStoreError("Document to replace was not found.")
                doc_id = str(replace_document_id)
                version_number = int(existing["version_number"]) + 1
                last_valid = version_number if activate_immediately else int(existing["last_valid_version"])
                if activate_immediately:
                    conn.execute(
                        "UPDATE datasource_knowledge_versions SET is_active = 0 "
                        "WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                        (int(user_id), str(datasource_id), doc_id),
                    )
                    conn.execute(
                        """
                        UPDATE datasource_documents
                        SET original_filename = ?, stored_filename = ?, file_ext = ?, file_size = ?,
                            file_hash = ?, version_number = ?, last_valid_version = ?,
                            status = ?, match_status = ?, match_score = ?, match_report_json = ?,
                            org_id = COALESCE(?, org_id), canonical_db_id = COALESCE(?, canonical_db_id),
                            source_removed = 0, source_removed_at = '', knowledge_deleted = 0,
                            knowledge_deleted_at = '', error_message = '', last_processed_at = ?, updated_at = ?
                        WHERE id = ? AND user_id = ? AND datasource_id = ?
                        """,
                        (
                            original_filename, stored_filename, file_ext, int(file_size),
                            file_hash, version_number, last_valid,
                            doc_status, match_status, float(match_score), json.dumps(match_report),
                            str(org_id) if org_id else None, str(canonical_db_id) if canonical_db_id else None,
                            now, now, doc_id, int(user_id), str(datasource_id),
                        ),
                    )
                else:
                    # Partial replacement of an active document: DO NOT overwrite active filename/stored_filename!
                    # Record pending replacement metadata inside summary_json of the new inactive version so
                    # the previous valid document remains 100% untouched if discarded.
                    summary = {
                        **summary,
                        "_pending_replacement": {
                            "original_filename": original_filename,
                            "stored_filename": stored_filename,
                            "file_ext": file_ext,
                            "file_size": int(file_size),
                            "file_hash": file_hash,
                            "match_score": float(match_score),
                            "match_report": match_report,
                        },
                    }
                    conn.execute(
                        "UPDATE datasource_documents SET updated_at = ? "
                        "WHERE id = ? AND user_id = ? AND datasource_id = ?",
                        (now, doc_id, int(user_id), str(datasource_id)),
                    )
            else:
                doc_id = str(uuid4())
                version_number = 1
                last_valid = 1 if activate_immediately else 0
                conn.execute(
                    """
                    INSERT INTO datasource_documents
                    (id, user_id, datasource_id, original_filename, stored_filename, file_ext,
                     file_size, file_hash, version_number, status, match_status, match_score,
                     match_report_json, last_valid_version, source_removed, source_removed_at,
                     knowledge_deleted, knowledge_deleted_at, error_message, last_processed_at,
                     org_id, canonical_db_id, knowledge_scope,
                     created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', 0, '', '', ?, ?, ?, 'private', ?, ?)
                    """,
                    (
                        doc_id, int(user_id), str(datasource_id), original_filename, stored_filename,
                        file_ext, int(file_size), file_hash, version_number, doc_status, match_status,
                        float(match_score), json.dumps(match_report), last_valid, now,
                        str(org_id) if org_id else None, str(canonical_db_id) if canonical_db_id else None,
                        now, now,
                    ),
                )

            conn.execute(
                """
                INSERT INTO datasource_knowledge_versions
                (id, user_id, datasource_id, document_id, version_number, file_hash,
                 target_fingerprint, schema_fingerprint, match_status, status, is_active,
                 extracted_json, relationships_json, summary_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ver_id, int(user_id), str(datasource_id), doc_id,
                    version_number, file_hash, target_fingerprint, schema_fingerprint,
                    match_status, doc_status, 1 if activate_immediately else 0,
                    json.dumps(extracted), json.dumps(relationships), json.dumps(summary), now,
                ),
            )
            active = (
                self._recompute_active_tx(conn, int(user_id), str(datasource_id), target_fingerprint, schema_fingerprint)
                if activate_immediately
                else None
            )

        if activate_immediately:
            self._invalidate_cache(user_id, datasource_id)
        return self.get_document(user_id, datasource_id, doc_id), active

    def confirm_partial_document(
        self,
        user_id: int,
        datasource_id: str,
        document_id: str,
        *,
        target_fingerprint: str = "",
        schema_fingerprint: str = "",
    ) -> tuple[dict, dict]:
        """Explicitly activate a PARTIALLY_MATCHED document (or pending partial replacement) after user review."""
        doc = self.get_document(user_id, datasource_id, document_id)
        now = datetime.now().isoformat()
        old_stored_to_delete = ""
        with self._connect() as conn:
            latest = conn.execute(
                "SELECT id, version_number, match_status, target_fingerprint, schema_fingerprint, summary_json "
                "FROM datasource_knowledge_versions "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ? ORDER BY version_number DESC LIMIT 1",
                (int(user_id), str(datasource_id), str(document_id)),
            ).fetchone()
            if latest is None or latest["match_status"] != "PARTIALLY_MATCHED":
                raise KnowledgeStoreError("Only partially matched documents require confirmation.")
            latest_summary = json.loads(latest["summary_json"] or "{}")
            pending_meta = latest_summary.pop("_pending_replacement", None)
            conn.execute(
                "UPDATE datasource_knowledge_versions SET is_active = 0 "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                (int(user_id), str(datasource_id), str(document_id)),
            )
            conn.execute(
                "UPDATE datasource_knowledge_versions SET is_active = 1, summary_json = ? WHERE id = ?",
                (json.dumps(latest_summary), latest["id"]),
            )
            if isinstance(pending_meta, dict):
                old_stored_to_delete = doc["stored_filename"]
                conn.execute(
                    """
                    UPDATE datasource_documents
                    SET original_filename = ?, stored_filename = ?, file_ext = ?, file_size = ?,
                        file_hash = ?, version_number = ?, last_valid_version = ?,
                        status = 'partially_matched', match_status = 'PARTIALLY_MATCHED',
                        match_score = ?, match_report_json = ?,
                        source_removed = 0, source_removed_at = '', knowledge_deleted = 0,
                        knowledge_deleted_at = '', last_processed_at = ?, updated_at = ?
                    WHERE id = ? AND user_id = ? AND datasource_id = ?
                    """,
                    (
                        pending_meta["original_filename"], pending_meta["stored_filename"],
                        pending_meta["file_ext"], int(pending_meta["file_size"]),
                        pending_meta["file_hash"], int(latest["version_number"]), int(latest["version_number"]),
                        float(pending_meta["match_score"]), json.dumps(pending_meta["match_report"]),
                        now, now, str(document_id), int(user_id), str(datasource_id),
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE datasource_documents
                    SET last_valid_version = ?, knowledge_deleted = 0, knowledge_deleted_at = '', updated_at = ?
                    WHERE id = ? AND user_id = ? AND datasource_id = ?
                    """,
                    (int(latest["version_number"]), now, str(document_id), int(user_id), str(datasource_id)),
                )
            active = self._recompute_active_tx(
                conn,
                int(user_id),
                str(datasource_id),
                target_fingerprint or latest["target_fingerprint"] or "",
                schema_fingerprint or latest["schema_fingerprint"] or "",
            )
        if old_stored_to_delete:
            self.delete_encrypted_file(user_id, datasource_id, old_stored_to_delete)
        self._invalidate_cache(user_id, datasource_id)
        self.record_audit(
            user_id, "document_partial_confirmed", "activated",
            datasource_id=datasource_id, document_id=document_id,
            details={"filename": doc["original_filename"], "version": latest["version_number"]},
        )
        return self.get_document(user_id, datasource_id, document_id), active

    def discard_pending_document(
        self,
        user_id: int,
        datasource_id: str,
        document_id: str,
    ) -> None:
        """Reject & clean up an unconfirmed PARTIALLY_MATCHED upload or pending partial replacement."""
        doc = self.get_document(user_id, datasource_id, document_id)
        with self._connect() as conn:
            latest_inactive = conn.execute(
                "SELECT id, summary_json FROM datasource_knowledge_versions "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ? AND is_active = 0 "
                "ORDER BY version_number DESC LIMIT 1",
                (int(user_id), str(datasource_id), str(document_id)),
            ).fetchone()
            if doc["learned_knowledge_active"]:
                # Pending partial replacement of an active document: discard ONLY the inactive replacement!
                if latest_inactive is None:
                    raise KnowledgeStoreError("No pending replacement found to discard.")
                meta = (json.loads(latest_inactive["summary_json"] or "{}")).get("_pending_replacement") or {}
                if meta.get("stored_filename"):
                    self.delete_encrypted_file(user_id, datasource_id, meta["stored_filename"])
                conn.execute("DELETE FROM datasource_knowledge_versions WHERE id = ?", (latest_inactive["id"],))
            else:
                self.delete_encrypted_file(user_id, datasource_id, doc["stored_filename"])
                conn.execute(
                    "DELETE FROM datasource_knowledge_versions WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
                conn.execute(
                    "DELETE FROM datasource_documents WHERE user_id = ? AND datasource_id = ? AND id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
        self._invalidate_cache(user_id, datasource_id)
        self.record_audit(
            user_id, "document_rejected", "rejected_partial_discarded",
            datasource_id=datasource_id, document_id="",
            details={
                "filename": doc["original_filename"],
                "match_status": "PARTIALLY_MATCHED",
                "reason": "User discarded partially matched document.",
            },
        )

    def remove_source_document(self, user_id: int, datasource_id: str, document_id: str) -> dict:
        """Remove the encrypted source document ONLY; preserve last valid learned knowledge.

        If the document has no active learned knowledge (e.g. unconfirmed partial doc or already deleted),
        purges the record completely so no orphan remains.
        """
        doc = self.get_document(user_id, datasource_id, document_id)
        file_deleted = self.delete_encrypted_file(user_id, datasource_id, doc["stored_filename"])
        has_learned = bool(doc["learned_knowledge_active"] and not doc["knowledge_deleted"])
        now = datetime.now().isoformat()

        if not has_learned:
            with self._connect() as conn:
                conn.execute(
                    "DELETE FROM datasource_knowledge_versions WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
                conn.execute(
                    "DELETE FROM datasource_documents WHERE user_id = ? AND datasource_id = ? AND id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
            self._invalidate_cache(user_id, datasource_id)
            self.record_audit(
                user_id, "document_source_removed", "purged_no_active_knowledge",
                datasource_id=datasource_id, document_id=document_id,
                details={"filename": doc["original_filename"], "file_deleted": file_deleted},
            )
            return {
                "id": document_id,
                "original_filename": doc["original_filename"],
                "source_removed": True,
                "source_status": "removed",
                "knowledge_status": "none",
                "learned_knowledge_active": False,
                "purged": True,
            }

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE datasource_documents
                SET stored_filename = '', source_removed = 1, source_removed_at = ?, updated_at = ?
                WHERE id = ? AND user_id = ? AND datasource_id = ?
                """,
                (now, now, str(document_id), int(user_id), str(datasource_id)),
            )
        self.record_audit(
            user_id, "document_source_removed", "success",
            datasource_id=datasource_id, document_id=document_id,
            details={
                "filename": doc["original_filename"],
                "file_deleted": file_deleted,
                "learned_knowledge_preserved": True,
            },
        )
        return self.get_document(user_id, datasource_id, document_id)

    def delete_learned_knowledge(
        self,
        user_id: int,
        datasource_id: str,
        document_id: str,
        *,
        target_fingerprint: str = "",
        schema_fingerprint: str = "",
    ) -> dict:
        """Explicitly delete learned knowledge from this document and recompute from remaining valid docs."""
        doc = self.get_document(user_id, datasource_id, document_id)
        now = datetime.now().isoformat()
        with self._connect() as conn:
            doc_scope_row = conn.execute(
                "SELECT org_id, canonical_db_id, knowledge_scope FROM datasource_documents "
                "WHERE id = ? AND user_id = ? AND datasource_id = ?",
                (str(document_id), int(user_id), str(datasource_id)),
            ).fetchone()
            conn.execute(
                "UPDATE datasource_knowledge_versions SET is_active = 0 "
                "WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                (int(user_id), str(datasource_id), str(document_id)),
            )
            if doc["source_removed"]:
                # Both source file and learned knowledge are now gone — purge dead tombstone cleanly.
                conn.execute(
                    "DELETE FROM datasource_knowledge_versions WHERE user_id = ? AND datasource_id = ? AND document_id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
                conn.execute(
                    "DELETE FROM datasource_documents WHERE user_id = ? AND datasource_id = ? AND id = ?",
                    (int(user_id), str(datasource_id), str(document_id)),
                )
            else:
                conn.execute(
                    """
                    UPDATE datasource_documents
                    SET knowledge_deleted = 1, knowledge_deleted_at = ?, updated_at = ?
                    WHERE id = ? AND user_id = ? AND datasource_id = ?
                    """,
                    (now, now, str(document_id), int(user_id), str(datasource_id)),
                )
            active = self._recompute_active_tx(conn, int(user_id), str(datasource_id), target_fingerprint, schema_fingerprint)
            if (
                doc_scope_row
                and doc_scope_row["knowledge_scope"] == "organization"
                and doc_scope_row["org_id"]
                and doc_scope_row["canonical_db_id"]
            ):
                self._recompute_org_shared_tx(
                    conn, str(doc_scope_row["org_id"]), str(doc_scope_row["canonical_db_id"])
                )
        self._invalidate_cache(user_id, datasource_id)
        self.record_audit(
            user_id, "learned_knowledge_deleted", "success",
            datasource_id=datasource_id, document_id=document_id,
            details={"filename": doc["original_filename"], "remaining_sources": active.get("source_count", 0)},
        )
        return active

    def delete_all_for_datasource(self, user_id: int, datasource_id: str) -> None:
        """Clean up documents and knowledge when a datasource connection is deleted."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT stored_filename, org_id, canonical_db_id, knowledge_scope "
                "FROM datasource_documents WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            ).fetchall()
            org_targets: set[tuple[str, str]] = set()
            for r in rows:
                if r["stored_filename"]:
                    self.delete_encrypted_file(user_id, datasource_id, r["stored_filename"])
                if r["knowledge_scope"] == "organization" and r["org_id"] and r["canonical_db_id"]:
                    org_targets.add((str(r["org_id"]), str(r["canonical_db_id"])))
            conn.execute(
                "DELETE FROM datasource_knowledge_versions WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            )
            conn.execute(
                "DELETE FROM datasource_documents WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            )
            conn.execute(
                "DELETE FROM datasource_active_knowledge WHERE user_id = ? AND datasource_id = ?",
                (int(user_id), str(datasource_id)),
            )
            for oid, cdb in org_targets:
                self._recompute_org_shared_tx(conn, oid, cdb)
        self._invalidate_cache(user_id, datasource_id)

    def mark_target_changed(self, user_id: int, datasource_id: str, new_target_fingerprint: str) -> None:
        """Prevent old knowledge from silently applying when a connection's DB target changes."""
        now = datetime.now().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE datasource_active_knowledge
                SET stale = 1, stale_reason = 'database_target_changed', updated_at = ?
                WHERE user_id = ? AND datasource_id = ?
                """,
                (now, int(user_id), str(datasource_id)),
            )
        self._invalidate_cache(user_id, datasource_id)
        self.record_audit(
            user_id, "datasource_target_changed", "revalidation_required",
            datasource_id=datasource_id,
            details={"new_target_fingerprint": new_target_fingerprint},
        )

    def check_and_mark_schema_drift(
        self,
        user_id: int,
        datasource_id: str,
        current_schema_fingerprint: str,
        *,
        db_schema: dict | None = None,
    ) -> bool:
        """Return True only when live schema genuinely broke active documentation.

        Automatically reconciles false-positive 'schema_changed' stale flags
        (e.g. from cosmetic introspection type-string changes) whenever all
        documented tables and columns still exist in the live schema, and
        clears stale flags when no active documentation exists.
        """
        active = self.get_active_knowledge(user_id, datasource_id)
        if not active or active.get("source_count", 0) == 0:
            if active and active.get("stale"):
                self._clear_stale_flag(user_id, datasource_id, current_schema_fingerprint)
            return False

        # Genuine target change (different host/database) still requires explicit revalidation.
        if active.get("stale") and active.get("stale_reason") == "database_target_changed":
            return True

        if not current_schema_fingerprint:
            return bool(active.get("stale"))

        stored_fp = active.get("schema_fingerprint") or ""
        if stored_fp == current_schema_fingerprint:
            if active.get("stale") and active.get("stale_reason") == "schema_changed":
                self._clear_stale_flag(user_id, datasource_id, current_schema_fingerprint)
                return False
            return bool(active.get("stale"))

        # Fingerprints differ: verify whether any documented table/column is actually missing!
        if isinstance(db_schema, dict) and db_schema.get("tables"):
            if self._documented_entities_exist(active.get("merged") or {}, db_schema):
                # All documented entities still exist in live schema — reconcile fingerprint cleanly!
                self._clear_stale_flag(user_id, datasource_id, current_schema_fingerprint)
                return False

        if stored_fp and stored_fp != current_schema_fingerprint and not active.get("stale"):
            now = datetime.now().isoformat()
            with self._connect() as conn:
                conn.execute(
                    """
                    UPDATE datasource_active_knowledge
                    SET stale = 1, stale_reason = 'schema_changed', updated_at = ?
                    WHERE user_id = ? AND datasource_id = ?
                    """,
                    (now, int(user_id), str(datasource_id)),
                )
            self._invalidate_cache(user_id, datasource_id)
            return True
        return bool(active.get("stale"))

    def _clear_stale_flag(self, user_id: int, datasource_id: str, new_schema_fingerprint: str = "") -> None:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            if new_schema_fingerprint:
                conn.execute(
                    """
                    UPDATE datasource_active_knowledge
                    SET stale = 0, stale_reason = '', schema_fingerprint = ?, updated_at = ?
                    WHERE user_id = ? AND datasource_id = ?
                    """,
                    (str(new_schema_fingerprint), now, int(user_id), str(datasource_id)),
                )
            else:
                conn.execute(
                    """
                    UPDATE datasource_active_knowledge
                    SET stale = 0, stale_reason = '', updated_at = ?
                    WHERE user_id = ? AND datasource_id = ?
                    """,
                    (now, int(user_id), str(datasource_id)),
                )
        self._invalidate_cache(user_id, datasource_id)

    @staticmethod
    def _documented_entities_exist(merged: dict[str, Any], db_schema: dict[str, Any]) -> bool:
        live_tables = {str(t).lower(): (info or {}) for t, info in (db_schema.get("tables") or {}).items()}
        if not live_tables:
            return False
        for tname in (merged.get("tables") or {}).keys():
            t_low = str(tname).split(".")[-1].lower()
            if t_low not in live_tables and str(tname).lower() not in live_tables:
                return False
        for col_key in (merged.get("columns") or {}).keys():
            parts = str(col_key).split(".")
            if len(parts) >= 2:
                t_low = parts[-2].lower()
                c_low = parts[-1].lower()
                t_info = live_tables.get(t_low)
                if t_info is None:
                    return False
                live_cols = {str(c).lower() for c in (t_info.get("columns") or {}).keys()}
                if c_low not in live_cols:
                    return False
        return True

    # ------------------------------------------------------------------
    # Multi-document merge & conflict detection
    # ------------------------------------------------------------------

    def _recompute_active_tx(
        self,
        conn: sqlite3.Connection,
        user_id: int,
        datasource_id: str,
        target_fingerprint: str,
        schema_fingerprint: str,
    ) -> dict:
        rows = conn.execute(
            """
            SELECT v.document_id, v.version_number, v.target_fingerprint, v.schema_fingerprint,
                   v.extracted_json, v.relationships_json, d.original_filename, d.source_removed
            FROM datasource_knowledge_versions v
            JOIN datasource_documents d
              ON d.id = v.document_id AND d.user_id = v.user_id AND d.datasource_id = v.datasource_id
            WHERE v.user_id = ? AND v.datasource_id = ? AND v.is_active = 1
              AND d.knowledge_deleted = 0
              AND v.match_status IN ('MATCHED', 'PARTIALLY_MATCHED')
            ORDER BY d.created_at ASC, v.version_number ASC
            """,
            (user_id, datasource_id),
        ).fetchall()

        merged: dict[str, Any] = {
            "database_descriptions": [],
            "schema_descriptions": {},
            "tables": {},
            "columns": {},
            "relationships": [],
            "primary_keys": {},
            "business_terms": {},
            "calculations": {},
            "date_semantics": {},
            "units_currency": {},
            "status_meanings": {},
            "business_rules": [],
            "data_quality_notes": [],
        }
        conflicts: list[dict[str, Any]] = []

        def _merge_named(bucket: dict, key: str, value: str, prov: dict, kind: str) -> None:
            k = key.strip()
            if not k or not value:
                return
            k_low = k.lower()
            existing_key = next((ek for ek in bucket if ek.lower() == k_low), None)
            if existing_key is None:
                bucket[k] = {"definition": value, "provenance": [prov], "has_conflict": False}
                return
            entry = bucket[existing_key]
            if _norm_text(entry["definition"]) == _norm_text(value):
                if prov not in entry["provenance"]:
                    entry["provenance"].append(prov)
                return
            entry["has_conflict"] = True
            entry.setdefault("alternatives", [])
            alt = {"definition": value, "provenance": prov}
            if alt not in entry["alternatives"]:
                entry["alternatives"].append(alt)
            conflicts.append({
                "kind": kind,
                "key": existing_key,
                "existing": {"definition": entry["definition"], "provenance": entry["provenance"][0]},
                "conflicting": {"definition": value, "provenance": prov},
            })

        rel_index: dict[tuple[str, str], dict] = {}
        eff_target_fp = target_fingerprint
        eff_schema_fp = schema_fingerprint

        for r in rows:
            prov = {
                "document_id": r["document_id"],
                "filename": r["original_filename"],
                "version": r["version_number"],
                "source_removed": bool(r["source_removed"]),
            }
            if not eff_target_fp and r["target_fingerprint"]:
                eff_target_fp = r["target_fingerprint"]
            if not eff_schema_fp and r["schema_fingerprint"]:
                eff_schema_fp = r["schema_fingerprint"]

            ext = json.loads(r["extracted_json"] or "{}")
            for desc in ext.get("database_descriptions") or []:
                if desc:
                    merged["database_descriptions"].append({"text": desc, "provenance": prov})
            for k, v in (ext.get("schema_descriptions") or {}).items():
                _merge_named(merged["schema_descriptions"], k, v, prov, "schema_description")
            for k, v in (ext.get("tables") or {}).items():
                _merge_named(merged["tables"], k, v, prov, "table_description")
            for k, v in (ext.get("columns") or {}).items():
                _merge_named(merged["columns"], k, v, prov, "column_description")
            for k, v in (ext.get("primary_keys") or {}).items():
                _merge_named(merged["primary_keys"], k, v, prov, "primary_key")
            for k, v in (ext.get("business_terms") or {}).items():
                _merge_named(merged["business_terms"], k, v, prov, "business_term")
            for k, v in (ext.get("calculations") or {}).items():
                _merge_named(merged["calculations"], k, v, prov, "calculation")
            for k, v in (ext.get("date_semantics") or {}).items():
                _merge_named(merged["date_semantics"], k, v, prov, "date_semantics")
            for k, v in (ext.get("units_currency") or {}).items():
                _merge_named(merged["units_currency"], k, v, prov, "units_currency")
            for k, v in (ext.get("status_meanings") or {}).items():
                _merge_named(merged["status_meanings"], k, v, prov, "status_meaning")
            for rule in ext.get("business_rules") or []:
                if rule:
                    merged["business_rules"].append({"rule": rule, "provenance": prov})
            for note in ext.get("data_quality_notes") or []:
                if note:
                    merged["data_quality_notes"].append({"note": note, "provenance": prov})

            for rel in json.loads(r["relationships_json"] or "[]"):
                src_key = (
                    f"{rel.get('from_table', '').lower()}.{rel.get('from_column', '').lower()}",
                    f"{rel.get('to_table', '').lower()}.{rel.get('to_column', '').lower()}",
                )
                from_only = src_key[0]
                rel_entry = {**rel, "provenance": [prov]}
                existing_same_from = [
                    existing for (f_col, t_col), existing in rel_index.items()
                    if f_col == from_only and t_col != src_key[1]
                ]
                if existing_same_from:
                    other = existing_same_from[0]
                    rel_entry["has_conflict"] = True
                    other["has_conflict"] = True
                    conflicts.append({
                        "kind": "relationship",
                        "key": from_only,
                        "existing": {
                            "definition": f"{other.get('from_table')}.{other.get('from_column')} -> {other.get('to_table')}.{other.get('to_column')}",
                            "provenance": other["provenance"][0],
                        },
                        "conflicting": {
                            "definition": f"{rel.get('from_table')}.{rel.get('from_column')} -> {rel.get('to_table')}.{rel.get('to_column')}",
                            "provenance": prov,
                        },
                    })
                if src_key in rel_index:
                    if prov not in rel_index[src_key]["provenance"]:
                        rel_index[src_key]["provenance"].append(prov)
                else:
                    rel_index[src_key] = rel_entry

        merged["relationships"] = list(rel_index.values())

        prev = conn.execute(
            "SELECT knowledge_version FROM datasource_active_knowledge WHERE user_id = ? AND datasource_id = ?",
            (user_id, datasource_id),
        ).fetchone()
        new_ver = (int(prev["knowledge_version"]) + 1) if prev else 1
        now = datetime.now().isoformat()

        conn.execute(
            """
            INSERT INTO datasource_active_knowledge
            (user_id, datasource_id, knowledge_version, target_fingerprint, schema_fingerprint,
             stale, stale_reason, merged_json, conflicts_json, source_count, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, '', ?, ?, ?, ?)
            ON CONFLICT(user_id, datasource_id) DO UPDATE SET
                knowledge_version = excluded.knowledge_version,
                target_fingerprint = excluded.target_fingerprint,
                schema_fingerprint = excluded.schema_fingerprint,
                stale = 0,
                stale_reason = '',
                merged_json = excluded.merged_json,
                conflicts_json = excluded.conflicts_json,
                source_count = excluded.source_count,
                updated_at = excluded.updated_at
            """,
            (
                user_id, datasource_id, new_ver, eff_target_fp, eff_schema_fp,
                json.dumps(merged), json.dumps(conflicts), len(rows), now,
            ),
        )
        return {
            "user_id": user_id,
            "datasource_id": datasource_id,
            "knowledge_version": new_ver,
            "target_fingerprint": eff_target_fp,
            "schema_fingerprint": eff_schema_fp,
            "stale": False,
            "stale_reason": "",
            "merged": merged,
            "conflicts": conflicts,
            "source_count": len(rows),
            "updated_at": now,
        }

    def get_active_knowledge(self, user_id: int, datasource_id: str) -> dict | None:
        key = (int(user_id), str(datasource_id))
        with self._lock:
            if key in self._active_cache:
                return self._active_cache[key]
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM datasource_active_knowledge WHERE user_id = ? AND datasource_id = ?",
                key,
            ).fetchone()
        if row is None or int(row["source_count"]) == 0:
            result = None
        else:
            result = {
                "user_id": int(row["user_id"]),
                "datasource_id": str(row["datasource_id"]),
                "knowledge_version": int(row["knowledge_version"]),
                "target_fingerprint": row["target_fingerprint"] or "",
                "schema_fingerprint": row["schema_fingerprint"] or "",
                "stale": bool(row["stale"]),
                "stale_reason": row["stale_reason"] or "",
                "merged": json.loads(row["merged_json"] or "{}"),
                "conflicts": json.loads(row["conflicts_json"] or "[]"),
                "source_count": int(row["source_count"]),
                "updated_at": row["updated_at"],
            }
        with self._lock:
            self._active_cache[key] = result
        return result

    def _recompute_org_shared_tx(self, conn, org_id: str, canonical_db_id: str) -> dict | None:
        """Recompute approved organization-wide knowledge for (org_id, canonical_db_id)."""
        rows = conn.execute(
            """
            SELECT kv.document_id, kv.version_number, kv.schema_fingerprint,
                   kv.extracted_json, kv.relationships_json, d.original_filename
            FROM datasource_knowledge_versions kv
            JOIN datasource_documents d ON d.id = kv.document_id
            WHERE d.org_id = ? AND d.canonical_db_id = ?
              AND d.knowledge_scope = 'organization'
              AND d.knowledge_deleted = 0
              AND kv.is_active = 1
            ORDER BY kv.created_at ASC
            """,
            (str(org_id), str(canonical_db_id)),
        ).fetchall()

        now = datetime.now().isoformat()
        if not rows:
            conn.execute(
                "DELETE FROM org_shared_knowledge WHERE org_id = ? AND canonical_db_id = ?",
                (str(org_id), str(canonical_db_id)),
            )
            return None

        merged: dict[str, Any] = {
            "tables": {}, "columns": {}, "relationships": [], "calculations": {},
            "business_terms": {}, "date_semantics": {}, "units_currency": {},
            "status_meanings": {}, "business_rules": [], "data_quality_notes": [],
        }
        doc_ids: list[str] = []
        schema_fp = ""
        for row in rows:
            doc_ids.append(str(row["document_id"]))
            if row["schema_fingerprint"]:
                schema_fp = str(row["schema_fingerprint"])
            ext = json.loads(row["extracted_json"] or "{}")
            rels = json.loads(row["relationships_json"] or "[]")
            prov = {"filename": row["original_filename"], "version": int(row["version_number"]), "scope": "organization"}
            for bucket in ("tables", "columns", "calculations", "business_terms", "date_semantics", "units_currency", "status_meanings"):
                for k, v in (ext.get(bucket) or {}).items():
                    defn = v.get("definition") if isinstance(v, dict) else str(v)
                    if defn:
                        merged[bucket][str(k)] = {"definition": str(defn), "provenance": [prov]}
            for rel in rels:
                if isinstance(rel, dict):
                    merged["relationships"].append({**rel, "provenance": [prov]})
            for rule in (ext.get("business_rules") or []):
                text_rule = rule.get("rule") if isinstance(rule, dict) else str(rule)
                if text_rule:
                    merged["business_rules"].append({"rule": str(text_rule), "provenance": prov})
            for note in (ext.get("data_quality_notes") or []):
                text_note = note.get("note") if isinstance(note, dict) else str(note)
                if text_note:
                    merged["data_quality_notes"].append({"note": str(text_note), "provenance": prov})

        existing = conn.execute(
            "SELECT knowledge_version FROM org_shared_knowledge WHERE org_id = ? AND canonical_db_id = ?",
            (str(org_id), str(canonical_db_id)),
        ).fetchone()
        new_ver = (int(existing["knowledge_version"]) + 1) if existing else 1
        conn.execute(
            """
            INSERT OR REPLACE INTO org_shared_knowledge
            (org_id, canonical_db_id, knowledge_version, schema_fingerprint,
             merged_json, conflicts_json, source_doc_ids_json, updated_at)
            VALUES (?, ?, ?, ?, ?, '[]', ?, ?)
            """,
            (
                str(org_id),
                str(canonical_db_id),
                new_ver,
                schema_fp,
                json.dumps(merged),
                json.dumps(doc_ids),
                now,
            ),
        )
        return {
            "org_id": str(org_id),
            "canonical_db_id": str(canonical_db_id),
            "knowledge_version": new_ver,
            "schema_fingerprint": schema_fp,
            "merged": merged,
            "conflicts": [],
            "source_doc_ids": doc_ids,
            "source_count": len(doc_ids),
            "updated_at": now,
        }

    def approve_document_for_org(
        self,
        owner_user_id: int,
        datasource_id: str,
        document_id: str,
        *,
        org_id: str,
        canonical_db_id: str,
        approved_by_user_id: int,
    ) -> dict:
        """Explicitly promote a validated document to organization-wide sharing (never automatic)."""
        now = datetime.now().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM datasource_documents WHERE id = ? AND user_id = ? AND datasource_id = ? AND knowledge_deleted = 0",
                (str(document_id), int(owner_user_id), str(datasource_id)),
            ).fetchone()
            if not row:
                raise KnowledgeStoreError("Document not found or knowledge was deleted.")
            active_ver = conn.execute(
                "SELECT 1 FROM datasource_knowledge_versions WHERE document_id = ? AND is_active = 1 LIMIT 1",
                (str(document_id),),
            ).fetchone()
            if not active_ver:
                raise KnowledgeStoreError("Only validated, active document knowledge can be shared with the organization.")
            conn.execute(
                """
                UPDATE datasource_documents
                SET org_id = ?, canonical_db_id = ?, knowledge_scope = 'organization',
                    approved_by_user_id = ?, approved_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(org_id), str(canonical_db_id), int(approved_by_user_id), now, now, str(document_id)),
            )
            org_summary = self._recompute_org_shared_tx(conn, org_id, canonical_db_id)
        self.record_audit(
            approved_by_user_id,
            "document_approved_org_scope",
            "approved",
            datasource_id=str(datasource_id),
            document_id=str(document_id),
            details={"org_id": str(org_id), "canonical_db_id": str(canonical_db_id)},
        )
        return org_summary or {}

    def revoke_org_document_approval(
        self,
        owner_user_id: int,
        datasource_id: str,
        document_id: str,
        *,
        actor_user_id: int,
    ) -> None:
        now = datetime.now().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT org_id, canonical_db_id FROM datasource_documents WHERE id = ? AND user_id = ? AND datasource_id = ?",
                (str(document_id), int(owner_user_id), str(datasource_id)),
            ).fetchone()
            if not row:
                raise KnowledgeStoreError("Document not found.")
            org_id, canonical_db_id = row["org_id"], row["canonical_db_id"]
            conn.execute(
                """
                UPDATE datasource_documents
                SET knowledge_scope = 'private', approved_by_user_id = NULL, approved_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (now, str(document_id)),
            )
            if org_id and canonical_db_id:
                self._recompute_org_shared_tx(conn, org_id, canonical_db_id)
        self.record_audit(
            actor_user_id, "document_org_scope_revoked", "private",
            datasource_id=str(datasource_id), document_id=str(document_id),
        )

    def get_org_shared_knowledge(self, org_id: str | None, canonical_db_id: str | None) -> dict | None:
        if not org_id or not canonical_db_id:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM org_shared_knowledge WHERE org_id = ? AND canonical_db_id = ?",
                (str(org_id), str(canonical_db_id)),
            ).fetchone()
        if not row:
            return None
        doc_ids = json.loads(row["source_doc_ids_json"] or "[]")
        if not doc_ids:
            return None
        return {
            "org_id": str(row["org_id"]),
            "canonical_db_id": str(row["canonical_db_id"]),
            "knowledge_version": int(row["knowledge_version"]),
            "schema_fingerprint": row["schema_fingerprint"] or "",
            "stale": False,
            "merged": json.loads(row["merged_json"] or "{}"),
            "conflicts": json.loads(row["conflicts_json"] or "[]"),
            "source_doc_ids": doc_ids,
            "source_count": len(doc_ids),
            "updated_at": row["updated_at"],
        }

    def get_effective_knowledge(
        self,
        user_id: int,
        datasource_id: str,
        *,
        org_id: str | None = None,
        canonical_db_id: str | None = None,
        schema_fp: str = "",
    ) -> dict | None:
        """Merge approved organization-wide knowledge + employee-private knowledge safely.

        Private knowledge takes precedence for the owning employee and is NEVER visible to others.
        """
        private = self.get_active_knowledge(user_id, datasource_id)
        org_shared = self.get_org_shared_knowledge(org_id, canonical_db_id)
        if org_shared and schema_fp and org_shared.get("schema_fingerprint") and org_shared["schema_fingerprint"] != schema_fp:
            # Org knowledge schema compatibility mismatch -> do not silently apply incompatible org docs
            org_shared = None

        if not private and not org_shared:
            return None
        if private and not org_shared:
            return private
        if org_shared and not private:
            return {
                **org_shared,
                "user_id": int(user_id),
                "datasource_id": str(datasource_id),
                "stale_reason": "",
                "org_knowledge_version": org_shared["knowledge_version"],
            }

        # Combine org_shared base + private employee overlay (private wins on key collision for that employee)
        org_m = org_shared["merged"] or {}
        priv_m = private["merged"] or {}
        merged: dict[str, Any] = {}
        for bucket in ("tables", "columns", "calculations", "business_terms", "date_semantics", "units_currency", "status_meanings"):
            combined_bucket = dict(org_m.get(bucket) or {})
            combined_bucket.update(priv_m.get(bucket) or {})
            merged[bucket] = combined_bucket
        merged["relationships"] = list(org_m.get("relationships") or []) + list(priv_m.get("relationships") or [])
        merged["business_rules"] = list(org_m.get("business_rules") or []) + list(priv_m.get("business_rules") or [])
        merged["data_quality_notes"] = list(org_m.get("data_quality_notes") or []) + list(priv_m.get("data_quality_notes") or [])
        return {
            "user_id": int(user_id),
            "datasource_id": str(datasource_id),
            "knowledge_version": int(private["knowledge_version"]) * 10000 + int(org_shared["knowledge_version"]),
            "org_knowledge_version": int(org_shared["knowledge_version"]),
            "target_fingerprint": private.get("target_fingerprint", ""),
            "schema_fingerprint": private.get("schema_fingerprint") or org_shared.get("schema_fingerprint", ""),
            "stale": bool(private.get("stale")),
            "stale_reason": private.get("stale_reason", ""),
            "merged": merged,
            "conflicts": list(org_shared.get("conflicts") or []) + list(private.get("conflicts") or []),
            "source_count": int(private["source_count"]) + int(org_shared["source_count"]),
            "updated_at": max(str(private.get("updated_at") or ""), str(org_shared.get("updated_at") or "")),
        }

    def has_active_knowledge(self, user_id: int, datasource_ids: list[str] | tuple[str, ...] | set[str]) -> bool:
        if not datasource_ids:
            return False
        for ds_id in datasource_ids:
            active = self.get_active_knowledge(user_id, str(ds_id))
            if active and active.get("source_count", 0) > 0 and not active.get("stale"):
                return True
        return False

    def datasource_knowledge_summary(self, user_id: int, datasource_id: str) -> dict:
        active = self.get_active_knowledge(user_id, datasource_id)
        docs = self.list_documents(user_id, datasource_id)
        active_source_docs = [d for d in docs if not d["source_removed"]]
        if not active:
            return {
                "has_active_knowledge": False,
                "knowledge_version": 0,
                "source_count": 0,
                "document_count": len(active_source_docs),
                "conflict_count": 0,
                "stale": False,
                "stale_reason": "",
                "updated_at": "",
            }
        merged = active.get("merged") or {}
        return {
            "has_active_knowledge": not active["stale"] and active["source_count"] > 0,
            "knowledge_version": active["knowledge_version"],
            "source_count": active["source_count"],
            "document_count": len(active_source_docs),
            "conflict_count": len(active.get("conflicts") or []),
            "stale": active["stale"],
            "stale_reason": active["stale_reason"],
            "updated_at": active["updated_at"],
            "counts": {
                "tables": len(merged.get("tables") or {}),
                "columns": len(merged.get("columns") or {}),
                "relationships": len(merged.get("relationships") or []),
                "business_terms": len(merged.get("business_terms") or {}),
                "calculations": len(merged.get("calculations") or {}),
                "business_rules": len(merged.get("business_rules") or []),
            },
        }

    @staticmethod
    def _doc_dict(
        row: sqlite3.Row,
        *,
        active_ver: sqlite3.Row | None = None,
        active_knowledge: sqlite3.Row | None = None,
    ) -> dict:
        source_removed = bool(row["source_removed"])
        knowledge_deleted = bool(row["knowledge_deleted"])
        learned_active = bool(active_ver is not None and not knowledge_deleted)
        is_stale = bool(active_knowledge and active_knowledge["stale"])
        pending_confirm = (
            row["match_status"] == "PARTIALLY_MATCHED"
            and not learned_active
            and not knowledge_deleted
        )

        # Mutually consistent, separated source_status and knowledge_status
        source_status = "removed" if source_removed else "stored"
        if knowledge_deleted:
            knowledge_status = "deleted"
        elif pending_confirm:
            knowledge_status = "pending_confirmation"
        elif learned_active:
            knowledge_status = "stale" if is_stale else "active"
        else:
            knowledge_status = "none"

        ext = (row["file_ext"] or "").lower()
        file_format = "PDF" if ext == ".pdf" else "DOCX" if ext == ".docx" else ext.lstrip(".").upper()

        return {
            "id": row["id"],
            "datasource_id": row["datasource_id"],
            "original_filename": row["original_filename"],
            "stored_filename": row["stored_filename"],
            "file_ext": ext,
            "file_format": file_format,
            "file_size": row["file_size"],
            "file_hash": row["file_hash"],
            "version_number": row["version_number"],
            "last_valid_version": row["last_valid_version"],
            "status": row["status"],
            "match_status": row["match_status"],
            "match_score": row["match_score"],
            "match_report": json.loads(row["match_report_json"] or "{}"),
            "source_removed": source_removed,
            "source_removed_at": row["source_removed_at"],
            "source_status": source_status,
            "knowledge_deleted": knowledge_deleted,
            "knowledge_deleted_at": row["knowledge_deleted_at"],
            "knowledge_status": knowledge_status,
            "learned_knowledge_active": learned_active,
            "awaiting_confirmation": pending_confirm,
            "knowledge_version": int(active_knowledge["knowledge_version"]) if (active_knowledge and learned_active) else 0,
            "active_version_summary": json.loads(active_ver["summary_json"] or "{}") if active_ver else None,
            "error_message": row["error_message"],
            "last_processed_at": row["last_processed_at"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
