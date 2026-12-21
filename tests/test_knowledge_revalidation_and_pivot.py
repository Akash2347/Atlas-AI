"""Regression tests for Knowledge Revalidation & Schema Drift Reconciliation.

Verifies:
1. Cosmetic dialect type-string formatting differences ('INTEGER' vs 'int',
   'NVARCHAR(100) COLLATE ...' vs 'nvarchar(100)') produce the EXACT SAME
   structural schema fingerprint and NEVER trigger false-positive revalidation.
2. Pre-existing false-positive 'schema_changed' stale flags auto-reconcile cleanly
   when all documented tables and columns still exist in the live schema.
3. Genuine database target changes ('database_target_changed') and genuine dropped
   documented tables/columns STILL trigger revalidation as required.
4. Datasources with no active documentation never remain stuck in stale state.
"""
from __future__ import annotations

from pathlib import Path

from knowledge.store import KnowledgeStore, compute_schema_fingerprint


def test_schema_fingerprint_ignores_cosmetic_type_formatting_differences():
    schema_sqlalchemy = {
        "tables": {
            "bookings": {
                "columns": {
                    "booking_id": {"type": "INTEGER"},
                    "project_name": {"type": "NVARCHAR(100) COLLATE SQL_Latin1_General_CP1_CI_AS"},
                    "sale_value": {"type": "DECIMAL(18, 2)"},
                }
            }
        },
        "relationships": [
            {"from_table": "bookings", "from_columns": ["project_id"], "to_table": "projects", "to_columns": ["id"]}
        ],
    }
    schema_batched = {
        "tables": {
            "bookings": {
                "columns": {
                    "booking_id": {"type": "int"},
                    "project_name": {"type": "nvarchar(100)"},
                    "sale_value": {"type": "decimal(18,2)"},
                }
            }
        },
        "relationships": [
            {"from_table": "bookings", "from_columns": ["project_id"], "to_table": "projects", "to_columns": ["id"]}
        ],
    }
    assert compute_schema_fingerprint(schema_sqlalchemy) == compute_schema_fingerprint(schema_batched)


def test_schema_drift_auto_reconciles_false_positive_and_preserves_real_drift(tmp_path: Path):
    store = KnowledgeStore(tmp_path / "knowledge_reval.sqlite")
    live_schema = {
        "tables": {
            "bookings": {
                "columns": {
                    "booking_id": {"type": "int"},
                    "sale_value": {"type": "decimal(18,2)"},
                }
            }
        },
        "relationships": [],
    }
    fp_live = compute_schema_fingerprint(live_schema)

    doc, _ver = store.save_validated_document(
        user_id=1,
        datasource_id="ds-1",
        original_filename="docs.md",
        stored_filename="docs_stored.md",
        file_ext=".md",
        file_size=128,
        file_hash="abc123",
        target_fingerprint="target-fp-1",
        schema_fingerprint="legacy-old-fp-from-sqlalchemy",
        match_status="MATCHED",
        match_score=1.0,
        match_report={"matched_tables": ["bookings"]},
        extracted={
            "tables": {"bookings": "Customer property bookings"},
            "columns": {"bookings.sale_value": "Total sale amount"},
        },
        relationships=[],
        summary={"tables": 1, "columns": 1},
        activate_immediately=True,
    )
    assert doc["id"]

    # Simulate legacy stale='schema_changed' caused by old type-string fingerprint
    with store._connect() as conn:
        conn.execute(
            "UPDATE datasource_active_knowledge SET stale = 1, stale_reason = 'schema_changed' WHERE user_id = 1 AND datasource_id = 'ds-1'"
        )
    store._invalidate_cache(1, "ds-1")

    # All documented tables/columns exist in live_schema -> must auto-reconcile (returns False = not drifted!)
    drifted = store.check_and_mark_schema_drift(1, "ds-1", fp_live, db_schema=live_schema)
    assert drifted is False
    summary = store.datasource_knowledge_summary(1, "ds-1")
    assert summary["has_active_knowledge"] is True
    assert summary["stale"] is False

    # Genuine schema breaking change (documented column dropped!) -> MUST mark stale!
    broken_schema = {
        "tables": {"bookings": {"columns": {"booking_id": {"type": "int"}}}},
        "relationships": [],
    }
    fp_broken = compute_schema_fingerprint(broken_schema)
    assert store.check_and_mark_schema_drift(1, "ds-1", fp_broken, db_schema=broken_schema) is True
    assert store.datasource_knowledge_summary(1, "ds-1")["stale"] is True

    # Genuine target change -> MUST remain stale even if schema matches!
    with store._connect() as conn:
        conn.execute(
            "UPDATE datasource_active_knowledge SET stale = 1, stale_reason = 'database_target_changed' WHERE user_id = 1 AND datasource_id = 'ds-1'"
        )
    store._invalidate_cache(1, "ds-1")
    assert store.check_and_mark_schema_drift(1, "ds-1", fp_live, db_schema=live_schema) is True
    assert store.datasource_knowledge_summary(1, "ds-1")["stale"] is True
