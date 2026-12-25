"""Versioned, domain-independent business metric catalog integrated into `knowledge/`.

Preserves reusable standard metric definitions, aliases/synonyms, qualifiers,
and unit dimensions without any datasource-specific hardcoding or separate
ontology execution engine. Datasource-specific uploaded documentation always
takes precedence over these general reference definitions.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any

_DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "metric_catalog.v1.json"
_WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text: str) -> list[str]:
    return _WORD_RE.findall((text or "").lower())


def validate_metric_catalog(payload: dict[str, Any], source: str | Path = "<memory>") -> dict[str, Any]:
    """Validate structure and referential integrity of a versioned metric catalog."""
    if not isinstance(payload, dict):
        raise ValueError(f"Metric catalog {source} must be a JSON object")
    if not isinstance(payload.get("catalog_id"), str) or not payload["catalog_id"].strip():
        raise ValueError(f"Metric catalog {source} has no catalog_id")
    if not isinstance(payload.get("version"), str) or not payload["version"].strip():
        raise ValueError(f"Metric catalog {source} has no version")
    metrics = payload.get("metrics")
    if not isinstance(metrics, list):
        raise ValueError(f"Metric catalog {source} must define a metrics list")
    ids: set[str] = set()
    for item in metrics:
        if not isinstance(item, dict) or not item.get("id") or not item.get("definition"):
            raise ValueError(f"Metric catalog {source} contains an incomplete metric entry")
        mid = str(item["id"])
        if mid in ids:
            raise ValueError(f"Metric catalog {source} has duplicate metric id: {mid}")
        ids.add(mid)
        if not isinstance(item.get("aliases"), list) or not item["aliases"]:
            raise ValueError(f"Metric catalog {source} metric '{mid}' must define at least one alias")
    for item in metrics:
        deps = set(item.get("dependencies") or [])
        if not deps <= ids:
            raise ValueError(f"Metric catalog {source} metric '{item['id']}' references unknown dependencies")
    return payload


@lru_cache(maxsize=4)
def load_metric_catalog(path: str | Path | None = None) -> dict[str, Any]:
    """Load and cache the validated versioned metric catalog."""
    target = Path(path) if path is not None else _DEFAULT_CATALOG_PATH
    payload = json.loads(target.read_text(encoding="utf-8"))
    return validate_metric_catalog(payload, target)


def match_metric_terms(question: str, *, catalog_path: str | Path | None = None, limit: int = 5) -> list[dict[str, Any]]:
    """Match domain-independent business metric aliases mentioned in a user question."""
    terms = _words(question)
    if not terms:
        return []
    catalog = load_metric_catalog(catalog_path)
    matches: list[tuple[int, int, str, dict[str, Any]]] = []
    for metric in catalog["metrics"]:
        for alias in metric["aliases"]:
            alias_terms = _words(alias)
            if not alias_terms:
                continue
            for idx in range(len(terms) - len(alias_terms) + 1):
                if terms[idx : idx + len(alias_terms)] == alias_terms:
                    matches.append((idx, idx + len(alias_terms), alias, metric))
    # Prefer longest non-overlapping alias spans (e.g. "gross profit margin" over "profit").
    filtered = [
        (alias, metric)
        for start, end, alias, metric in matches
        if not any(
            o_start <= start and end <= o_end and (o_end - o_start) > (end - start)
            for o_start, o_end, _, _ in matches
        )
    ]
    deduped: dict[str, dict[str, Any]] = {}
    for alias, metric in filtered:
        mid = metric["id"]
        if mid not in deduped:
            deduped[mid] = {
                "id": mid,
                "matched_alias": alias,
                "definition": metric["definition"],
                "formulas": [f.get("expression") for f in (metric.get("formulas") or []) if f.get("expression")],
                "unit_dimensions": metric.get("unit_dimensions") or {},
            }
        if len(deduped) >= limit:
            break
    return list(deduped.values())


def catalog_summary(catalog_path: str | Path | None = None) -> dict[str, Any]:
    catalog = load_metric_catalog(catalog_path)
    return {
        "catalog_id": catalog["catalog_id"],
        "version": catalog["version"],
        "metric_count": len(catalog["metrics"]),
        "unit_families": sorted((catalog.get("units") or {}).keys()),
        "qualifiers": list(catalog.get("qualifiers") or []),
    }
