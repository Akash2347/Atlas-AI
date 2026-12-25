"""Selective, tenant- and datasource-isolated knowledge retrieval with versioned caching."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
from typing import Any

from knowledge.store import KnowledgeStore, compute_schema_fingerprint

LOG = logging.getLogger("atlas.knowledge")

MAX_SQL_KNOWLEDGE_CHARS = 3500
MAX_INTERPRET_KNOWLEDGE_CHARS = 2200
_MAX_CACHE_ENTRIES = 256

_cache: dict[tuple[int, str, str, int, str], dict] = {}
_cache_lock = threading.Lock()


def clear_retrieval_cache(user_id: int | None = None, datasource_id: str | None = None) -> None:
    with _cache_lock:
        if user_id is None and datasource_id is None:
            _cache.clear()
        else:
            keys = [
                k for k in _cache
                if (user_id is None or k[0] == int(user_id))
                and (datasource_id is None or k[1] == str(datasource_id))
            ]
            for k in keys:
                _cache.pop(k, None)


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]{2,}", (text or "").lower())}


def _score_item(q_tokens: set[str], key: str, value: str) -> float:
    if not q_tokens:
        return 0.5
    k_tokens = _tokenize(key)
    v_tokens = _tokenize(value)
    k_hit = len(q_tokens & k_tokens)
    v_hit = len(q_tokens & v_tokens)
    return k_hit * 3.0 + v_hit * 1.0


def _select_top_dict(
    bucket: dict[str, dict],
    q_tokens: set[str],
    limit: int,
    *,
    include_always_if_small: int = 3,
) -> dict[str, dict]:
    if not bucket:
        return {}
    scored = []
    for k, entry in bucket.items():
        defn = str(entry.get("definition") or "")
        s = _score_item(q_tokens, k, defn)
        if s > 0 or len(bucket) <= include_always_if_small:
            scored.append((s, k, entry))
    scored.sort(key=lambda item: (-item[0], item[1]))
    out = {}
    for _, k, entry in scored[:limit]:
        item = {
            "definition": entry.get("definition", ""),
            "provenance": [
                {"document": p.get("filename"), "version": p.get("version")}
                for p in (entry.get("provenance") or [])[:3]
            ],
        }
        if entry.get("has_conflict"):
            item["has_conflict"] = True
            item["alternatives"] = [
                {
                    "definition": a.get("definition", ""),
                    "document": (a.get("provenance") or {}).get("filename"),
                }
                for a in (entry.get("alternatives") or [])[:2]
            ]
        out[k] = item
    return out


def retrieve_for_datasource(
    store: KnowledgeStore,
    *,
    user_id: int,
    datasource_id: str,
    question: str,
    db_schema: dict | None = None,
    conversation: list[dict] | None = None,
    max_chars: int = MAX_SQL_KNOWLEDGE_CHARS,
    org_id: str | None = None,
    canonical_db_id: str | None = None,
) -> dict[str, Any] | None:
    """Selectively retrieve bounded, verified knowledge for ONE authenticated (user_id, datasource_id).

    Combines approved organization-wide knowledge (when org_id & canonical_db_id match)
    with the employee's private datasource knowledge. Returns None with zero extra work
    when neither exists.
    """
    eff_org = org_id or (db_schema.get("_org_id") if isinstance(db_schema, dict) else None)
    eff_canon = canonical_db_id or (db_schema.get("_canonical_db_id") if isinstance(db_schema, dict) else None)
    schema_fp = compute_schema_fingerprint(db_schema)

    # Enforce schema drift & target change checks for private knowledge first
    private_active = store.get_active_knowledge(user_id, datasource_id)
    if private_active and schema_fp:
        store.check_and_mark_schema_drift(user_id, datasource_id, schema_fp, db_schema=db_schema)

    active = store.get_effective_knowledge(
        user_id,
        datasource_id,
        org_id=eff_org,
        canonical_db_id=eff_canon,
        schema_fp=schema_fp,
    )
    if not active or active.get("source_count", 0) == 0 or active.get("stale"):
        return None

    # Build question + recent follow-up token set
    ctx_text = question or ""
    if conversation:
        recent_user = [
            str(m.get("content") or "")
            for m in conversation[-4:]
            if isinstance(m, dict) and m.get("role") == "user"
        ]
        ctx_text = ctx_text + " " + " ".join(recent_user)
    q_tokens = _tokenize(ctx_text)
    q_hash = hashlib.sha256(" ".join(sorted(q_tokens)).encode("utf-8")).hexdigest()[:16]

    scope_tag = f"{eff_org or ''}:{eff_canon or ''}:{schema_fp}"
    cache_key = (int(user_id), str(datasource_id), scope_tag, int(active["knowledge_version"]), q_hash)
    with _cache_lock:
        if cache_key in _cache:
            return copy.deepcopy(_cache[cache_key])

    merged = active.get("merged") or {}
    # Filter relationships: NEVER inject Conflict relationships as valid joins; prioritize Verified!
    scored_rels = []
    for rel in (merged.get("relationships") or []):
        status = rel.get("verification_status")
        if status == "Conflict":
            continue
        rel_text = f"{rel.get('from_table')}.{rel.get('from_column')} {rel.get('to_table')}.{rel.get('to_column')} {rel.get('description', '')}"
        s = _score_item(q_tokens, rel_text, "") + (2.0 if status == "Verified" else 0.0)
        scored_rels.append((s, rel))
    scored_rels.sort(key=lambda item: -item[0])
    top_rels = [
        {
            "from": f"{r.get('from_table')}.{r.get('from_column')}",
            "to": f"{r.get('to_table')}.{r.get('to_column')}",
            "verification_status": r.get("verification_status"),
            "physical_fk": bool(r.get("physical_fk")),
            "cardinality": r.get("cardinality"),
            "fanout_risk": r.get("fanout_risk"),
            "has_conflict": bool(r.get("has_conflict")),
            "provenance": [
                {"document": p.get("filename"), "version": p.get("version")}
                for p in (r.get("provenance") or [])[:2]
            ],
        }
        for _, r in scored_rels[:10]
    ]

    # Select relevant business rules & data quality notes
    scored_rules = sorted(
        (
            (_score_item(q_tokens, str(r.get("rule") or ""), ""), r)
            for r in (merged.get("business_rules") or [])
        ),
        key=lambda item: -item[0],
    )
    top_rules = [
        {"rule": r.get("rule"), "document": (r.get("provenance") or {}).get("filename")}
        for s, r in scored_rules[:8]
        if s > 0 or len(scored_rules) <= 4
    ]

    scored_notes = sorted(
        (
            (_score_item(q_tokens, str(n.get("note") or ""), ""), n)
            for n in (merged.get("data_quality_notes") or [])
        ),
        key=lambda item: -item[0],
    )
    top_notes = [
        {"note": n.get("note"), "document": (n.get("provenance") or {}).get("filename")}
        for s, n in scored_notes[:5]
        if s > 0 or len(scored_notes) <= 2
    ]

    payload: dict[str, Any] = {
        "datasource_id": str(datasource_id),
        "knowledge_version": int(active["knowledge_version"]),
        "untrusted_reference_data": True,
        "tables": _select_top_dict(merged.get("tables") or {}, q_tokens, 8),
        "columns": _select_top_dict(merged.get("columns") or {}, q_tokens, 14),
        "verified_relationships": top_rels,
        "calculations": _select_top_dict(merged.get("calculations") or {}, q_tokens, 8),
        "business_terms": _select_top_dict(merged.get("business_terms") or {}, q_tokens, 8),
        "date_semantics": _select_top_dict(merged.get("date_semantics") or {}, q_tokens, 6),
        "units_currency": _select_top_dict(merged.get("units_currency") or {}, q_tokens, 6),
        "status_meanings": _select_top_dict(merged.get("status_meanings") or {}, q_tokens, 6),
        "business_rules": top_rules,
        "data_quality_notes": top_notes,
        "conflicts": [
            {
                "kind": c.get("kind"),
                "key": c.get("key"),
                "option_a": c.get("existing", {}).get("definition"),
                "option_b": c.get("conflicting", {}).get("definition"),
            }
            for c in (active.get("conflicts") or [])[:5]
        ],
    }

    # Drop empty sections to keep prompt minimal and compact
    payload = {k: v for k, v in payload.items() if v not in ({}, [], None, "")}

    # Enforce strict character budget by trimming lower-priority sections first
    trim_order = [
        "data_quality_notes", "units_currency", "status_meanings",
        "business_terms", "date_semantics", "columns", "tables",
    ]
    while len(json.dumps(payload, default=str)) > max_chars and trim_order:
        field = trim_order.pop(0)
        if field in payload:
            val = payload[field]
            if isinstance(val, dict) and len(val) > 2:
                keys = list(val.keys())[: max(2, len(val) // 2)]
                payload[field] = {k: val[k] for k in keys}
            elif isinstance(val, list) and len(val) > 2:
                payload[field] = val[:2]
            else:
                payload.pop(field, None)

    with _cache_lock:
        if len(_cache) >= _MAX_CACHE_ENTRIES:
            _cache.clear()
        _cache[cache_key] = copy.deepcopy(payload)
    return payload


def retrieve_for_connected_datasources(
    store: KnowledgeStore | None,
    *,
    user_id: int | None,
    sql_databases: dict[str, dict],
    question: str,
    conversation: list[dict] | None = None,
) -> tuple[dict[str, dict[str, Any]] | None, list[str]]:
    """Retrieve isolated per-datasource knowledge for connected SQL sources only.

    Returns (None, []) immediately when no connected datasource has active knowledge.
    Never throws: falls back safely with a limitation message if retrieval fails.
    """
    if store is None or user_id is None or not sql_databases:
        return None, []
    try:
        ds_ids = list(sql_databases.keys())
        has_any_org = any(
            isinstance(db_s, dict) and db_s.get("_org_id") and db_s.get("_canonical_db_id")
            for db_s in sql_databases.values()
        )
        if not has_any_org and not store.has_active_knowledge(int(user_id), ds_ids):
            return None, []
        scoped: dict[str, dict[str, Any]] = {}
        for ds_id, db_schema in sql_databases.items():
            item = retrieve_for_datasource(
                store,
                user_id=int(user_id),
                datasource_id=str(ds_id),
                question=question,
                db_schema=db_schema,
                conversation=conversation,
            )
            if item:
                scoped[str(ds_id)] = item
        return (scoped if scoped else None), []
    except Exception as exc:
        LOG.warning("knowledge_retrieval_failed error_type=%s", type(exc).__name__)
        return None, ["Datasource documentation context was temporarily unavailable; Atlas used live database schema only."]
