"""Regression tests confirming clean removal of legacy ontology and consolidation into knowledge/."""
from __future__ import annotations

import importlib

import pytest

import config
from db.models import METADATA
from knowledge.metric_catalog import (
    catalog_summary,
    load_metric_catalog,
    match_metric_terms,
    validate_metric_catalog,
)


@pytest.mark.parametrize(
    "module_name",
    [
        "metadata.ontology",
        "metadata.metric_intelligence",
        "metadata.business_metadata",
    ],
)
def test_legacy_ontology_modules_are_removed(module_name: str):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module_name)


def test_obsolete_ontology_config_flags_and_db_table_removed():
    for flag in (
        "ATLAS_FINANCIAL_ONTOLOGY_ENABLED",
        "ATLAS_COMMERCE_ONTOLOGY_ENABLED",
        "ATLAS_CUSTOMER_ONTOLOGY_ENABLED",
        "ATLAS_MARKETING_ONTOLOGY_ENABLED",
        "ATLAS_OPERATIONS_ONTOLOGY_ENABLED",
        "ATLAS_METRIC_INTELLIGENCE_ENABLED",
        "ATLAS_FINANCIAL_ONTOLOGY_CONFIG_SOURCE",
    ):
        assert not hasattr(config, flag), f"Obsolete config flag still present: {flag}"
    assert "analytical_metadata" not in METADATA.tables


def test_knowledge_metric_catalog_preserves_domain_independent_definitions():
    catalog = load_metric_catalog()
    summary = catalog_summary()
    assert summary["catalog_id"] == "atlas_standard_metrics"
    assert summary["version"] == "1.0.0"
    assert summary["metric_count"] == 32
    assert "currency" in summary["unit_families"]
    assert "percentage" in summary["unit_families"]
    assert len(catalog["qualifiers"]) >= 6

    matched = match_metric_terms("Show monthly gross profit and average order value")
    ids = {m["id"] for m in matched}
    assert "finance.gross_profit" in ids
    assert "commerce.average_order_value" in ids
    assert all(m["definition"] for m in matched)


def test_metric_catalog_validation_rejects_malformed_entries():
    with pytest.raises(ValueError, match="duplicate metric id"):
        validate_metric_catalog({
            "catalog_id": "bad",
            "version": "1.0.0",
            "metrics": [
                {"id": "m1", "aliases": ["a"], "definition": "d1"},
                {"id": "m1", "aliases": ["b"], "definition": "d2"},
            ],
        })
    with pytest.raises(ValueError, match="unknown dependencies"):
        validate_metric_catalog({
            "catalog_id": "bad",
            "version": "1.0.0",
            "metrics": [
                {"id": "m1", "aliases": ["a"], "definition": "d1", "dependencies": ["missing.metric"]},
            ],
        })


def test_core_atlas_modules_import_cleanly_without_ontology():
    for mod in (
        "agent.orchestrator",
        "agent.gemini_qwen_pipeline",
        "agent.reasoning.engine",
        "agent.verification.question_constraints",
        "agent.verification.constraint_registry",
        "knowledge.store",
        "knowledge.processor",
        "knowledge.retrieval",
        "web_api.formatters",
    ):
        importlib.import_module(mod)
