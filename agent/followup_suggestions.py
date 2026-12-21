"""Context-aware, schema-grounded follow-up question generation and validation.

Generates and validates analyst-grade follow-up questions dynamically from:
- the user's latest question and prior conversation turns,
- Atlas's generated answer and executed result rows/columns,
- resolved column semantics (distinguishing monetary metrics, counts, percentages,
  measurements, dates, categories, and identifiers),
- verified physical schema and foreign-key relationships across connected sources.

No hardcoded datasets, table names, project names, column names, or static templates.
"""
from __future__ import annotations

import re
from typing import Any

from web_api.formatters import (
    _classify_column_semantic,
    _internal_field,
    _is_currency_meta_column,
    _is_number,
    _normalize_phrase,
    _pluralize_unit,
    _question_entity,
    column_semantics,
)

_STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "from", "with", "by",
    "and", "or", "is", "are", "was", "were", "be", "been", "do", "does", "did",
    "we", "our", "us", "me", "my", "you", "your", "it", "its", "their", "this",
    "that", "these", "those", "show", "tell", "give", "list", "get", "find",
    "what", "which", "who", "how", "much", "many", "all", "each", "every",
    "please", "can", "could", "would", "have", "has", "had", "make", "made",
    "generated", "generate", "recorded", "record", "across", "per", "about",
})

_INTERNAL_JARGON_RE = re.compile(
    r"\b(?:qwen|gemini|ollama|nvidia|glm|openai|token\s*lab|sql\s+query|select\s+\*|"
    r"database_id|source_id|foreign\s+key|primary\s+key|varchar|nvarchar|bigint|int64|float64)\b",
    re.I,
)

_NUMERIC_DB_TYPE_RE = re.compile(
    r"(?:int|decimal|numeric|number|float|double|real|money|currency)",
    re.I,
)
_DATE_DB_TYPE_RE = re.compile(
    r"(?:date|time|timestamp|datetime|year)",
    re.I,
)
_BOOL_DB_TYPE_RE = re.compile(r"(?:bool|bit)", re.I)
_TEXT_BLOB_COL_RE = re.compile(
    r"\b(?:description|notes?|comments?|remarks?|summary|address|url|link|path|json|payload|raw|body|message|email|phone|password|hash|token)\b",
    re.I,
)
_ENTITY_NAME_HINT_RE = re.compile(
    r"\b(?:name|title|label|project|customer|client|product|item|employee|vendor|supplier|store|branch|account|campaign|brand|company|organization|hospital|school|course|agent|rep|manager)\b",
    re.I,
)
_CATEGORY_HINT_RE = re.compile(
    r"\b(?:type|kind|category|segment|status|state|stage|region|city|country|zone|area|department|division|channel|tier|grade|class|group|mode|source|medium|line|sector|industry|location|phase)\b",
    re.I,
)

# Concept groups for verifying whether a model-proposed question references unavailable metrics.
_CONCEPT_GUARDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("profit", re.compile(r"\b(?:profit|profits|profitability|profitable|net\s+income|earnings|ebitda)\b", re.I)),
    ("loss", re.compile(r"\b(?:loss|losses|deficit)\b", re.I)),
    ("revenue", re.compile(r"\b(?:revenue|revenues|turnover|gmv|arr|mrr|sales\s+value|sales\s+amount|sales\s+revenue)\b", re.I)),
    ("cost", re.compile(r"\b(?:cost|costs|expense|expenses|expenditure|expenditures|spend|spending|cogs|capex|opex|budget|budgets)\b", re.I)),
    ("margin", re.compile(r"\b(?:margin|margins|roi|markup)\b", re.I)),
    ("discount", re.compile(r"\b(?:discount|discounts|rebate|rebates)\b", re.I)),
    ("tax", re.compile(r"\b(?:tax|taxes|gst|vat)\b", re.I)),
    ("salary", re.compile(r"\b(?:salary|salaries|wage|wages|payroll|compensation|bonus)\b", re.I)),
    ("temporal", re.compile(r"\b(?:month|monthly|year|yearly|annual|quarter|quarterly|week|weekly|daily|over\s+time|trend|trends|yoy|mom|qoq)\b", re.I)),
)

_DIMENSION_NOUN_GUARD_RE = re.compile(
    r"\b(?:by|across|per)\s+(?:each\s+|all\s+|different\s+)?([a-z][a-z0-9_\s]{1,28}?)(?:[?.!,]|$|\s+(?:and|or|in|for|with|to)\b)",
    re.I,
)

_MONETARY_CLAIM_WORDS_RE = re.compile(
    r"(?:₹|\$|€|£|¥|\b(?:revenue|revenues|profit|profits|cost|costs|expense|expenses|expenditure|"
    r"spend|spending|budget|price|pricing|rupees?|dollars?|euros?|pounds?|inr|usd|eur|gbp|monetary|financial)\b)",
    re.I,
)


def _human_col(name: str) -> str:
    norm = _normalize_phrase(name).strip()
    if not norm:
        return name
    words = []
    for word in norm.split():
        if word.isupper() and len(word) <= 5:
            words.append(word)
        else:
            words.append(word.lower())
    return " ".join(words)


def _singularize(word: str) -> str:
    w = word.strip()
    low = w.lower()
    if low.endswith("ies") and len(w) > 3:
        return w[:-3] + "y"
    if low.endswith(("ses", "xes", "zes", "ches", "shes")) and len(w) > 4:
        return w[:-2]
    if low.endswith("s") and not low.endswith(("ss", "us", "is")) and len(w) > 2:
        return w[:-1]
    return w


def _pluralize_phrase(phrase: str) -> str:
    parts = phrase.strip().split()
    if not parts:
        return "records"
    last = parts[-1]
    if last.lower().endswith("s"):
        return phrase.strip()
    return " ".join([*parts[:-1], _pluralize_unit(last)])


def _singular_entity_noun(entity_col: str | None, table_name: str | None) -> str:
    if entity_col:
        cleaned = re.sub(r"\b(?:name|title|label|id|code|number)\b", "", _normalize_phrase(entity_col), flags=re.I).strip()
        if cleaned:
            return _singularize(cleaned.lower())
        return _singularize(_human_col(entity_col))
    if table_name:
        base = table_name.split(".")[-1].split("::")[-1]
        cleaned = _normalize_phrase(base).strip().lower()
        if cleaned and cleaned not in {"data", "sheet1", "sheet", "table", "records"}:
            return _singularize(cleaned)
    return "record"


def _extract_queried_tables(sql: str | None, dialect: str | None, known_tables: set[str]) -> list[str]:
    if not sql or not isinstance(sql, str):
        return []
    found: list[str] = []
    try:
        import sqlglot
        from sqlglot import exp
        read_dialect = {"mssql": "tsql", "mysql": "mysql", "sqlite": "sqlite"}.get(str(dialect or "sqlite").lower(), None)
        tree = sqlglot.parse_one(sql, read=read_dialect)
        for tbl in tree.find_all(exp.Table):
            raw_name = tbl.name
            schema_prefix = tbl.db
            candidates = [
                f"{schema_prefix}.{raw_name}" if schema_prefix else "",
                raw_name,
            ]
            for cand in candidates:
                if not cand:
                    continue
                for known in known_tables:
                    if known == cand or known.casefold() == cand.casefold() or known.split(".")[-1].casefold() == raw_name.casefold():
                        if known not in found:
                            found.append(known)
    except Exception:
        sql_low = sql.casefold()
        for known in known_tables:
            short = known.split(".")[-1].casefold()
            if short and re.search(rf"\b{re.escape(short)}\b", sql_low):
                if known not in found:
                    found.append(known)
    return found


def _classify_schema_column(
    col_name: str,
    col_meta: Any,
    fk_columns: set[str],
    resolved_result_sem: dict[str, str] | None = None,
    sample_values: list[Any] | None = None,
) -> dict[str, Any]:
    """Classify a physical schema column into semantic category & analyst role."""
    db_type = ""
    is_pk = False
    if isinstance(col_meta, dict):
        db_type = str(col_meta.get("type") or "")
        is_pk = bool(col_meta.get("primary_key") or col_meta.get("pk"))
    elif col_meta is not None:
        db_type = str(col_meta)

    is_fk = col_name in fk_columns
    sql_ev = {
        "db_types": [db_type.upper()] if db_type else [],
        "is_pk": is_pk,
    }
    inferred = dict(_classify_column_semantic(col_name, sql_ev, "", None, None, False))
    if resolved_result_sem and resolved_result_sem.get("type") not in {None, "unknown"}:
        inferred["type"] = resolved_result_sem["type"]
        if resolved_result_sem.get("role"):
            inferred["role"] = resolved_result_sem["role"]

    sem_type = inferred.get("type", "unknown")
    role = inferred.get("role", sem_type)
    norm_low = _normalize_phrase(col_name).casefold()

    has_numeric_samples = bool(sample_values and any(_is_number(v) for v in sample_values))
    has_string_samples = bool(
        sample_values
        and any(isinstance(v, str) and v.strip() and not _is_number(v) for v in sample_values)
    )
    is_string_db = bool(re.search(r"(?:char|text|string|clob|object|\bstr\b)", db_type, re.I))
    is_categorical_or_name_col = bool(
        re.search(
            r"(?:^|\b)(?:name|names|title|titles|label|labels|type|types|kind|category|categories|"
            r"status|state|stage|region|city|country|segment|department|division|channel|tier|grade|class)(?:\b|$)",
            norm_low,
        )
    )

    if is_pk or is_fk or sem_type == "identifier":
        return {"name": col_name, "label": _human_col(col_name), "kind": "identifier", "semantic_type": "identifier", "role": "identifier"}

    if _BOOL_DB_TYPE_RE.search(db_type) or sem_type == "boolean":
        return {"name": col_name, "label": _human_col(col_name), "kind": "category", "semantic_type": "boolean", "role": "category"}

    if sem_type == "date" or _DATE_DB_TYPE_RE.search(db_type):
        return {"name": col_name, "label": _human_col(col_name), "kind": "temporal", "semantic_type": "date", "role": "temporal"}

    # Text/categorical columns (by physical type, string row values, or explicit name/category suffix) are never numeric metrics.
    if (is_string_db or has_string_samples or is_categorical_or_name_col) and not has_numeric_samples:
        if _TEXT_BLOB_COL_RE.search(norm_low):
            return {"name": col_name, "label": _human_col(col_name), "kind": "text_detail", "semantic_type": "text", "role": "detail"}
        if _CATEGORY_HINT_RE.search(norm_low):
            return {"name": col_name, "label": _human_col(col_name), "kind": "category", "semantic_type": "category", "role": "category"}
        if _ENTITY_NAME_HINT_RE.search(norm_low):
            return {"name": col_name, "label": _human_col(col_name), "kind": "entity", "semantic_type": "entity", "role": "entity"}
        return {"name": col_name, "label": _human_col(col_name), "kind": "category", "semantic_type": "category", "role": "category"}

    if sem_type == "currency":
        return {"name": col_name, "label": _human_col(col_name), "kind": "metric", "semantic_type": "currency", "role": role or "monetary", "is_monetary": True}

    if sem_type == "count":
        return {"name": col_name, "label": _human_col(col_name), "kind": "metric", "semantic_type": "count", "role": "count", "unit": inferred.get("unit"), "is_monetary": False}

    if sem_type in {"percentage", "percentage_fraction", "ratio"}:
        return {"name": col_name, "label": _human_col(col_name), "kind": "metric", "semantic_type": sem_type, "role": role or sem_type, "is_monetary": False}

    is_numeric_db = bool(_NUMERIC_DB_TYPE_RE.search(db_type)) and not has_string_samples

    if sem_type in {"duration", "measurement", "ranking"} or is_numeric_db or has_numeric_samples:
        if re.fullmatch(r"(?:year|fiscal\s+year|calendar\s+year|month|quarter|week)", norm_low):
            return {"name": col_name, "label": _human_col(col_name), "kind": "temporal", "semantic_type": "date", "role": "temporal"}
        return {"name": col_name, "label": _human_col(col_name), "kind": "metric", "semantic_type": sem_type if sem_type != "unknown" else "numeric", "role": role if role != "unknown" else "numeric", "is_monetary": False}

    if _TEXT_BLOB_COL_RE.search(norm_low):
        return {"name": col_name, "label": _human_col(col_name), "kind": "text_detail", "semantic_type": "text", "role": "detail"}

    if _CATEGORY_HINT_RE.search(norm_low):
        return {"name": col_name, "label": _human_col(col_name), "kind": "category", "semantic_type": "category", "role": "category"}

    if _ENTITY_NAME_HINT_RE.search(norm_low):
        return {"name": col_name, "label": _human_col(col_name), "kind": "entity", "semantic_type": "entity", "role": "entity"}

    return {"name": col_name, "label": _human_col(col_name), "kind": "category", "semantic_type": "category", "role": "category"}


def build_suggestion_schema_context(
    result: dict | None,
    schema: dict | None = None,
    question: str = "",
    history: list[dict] | None = None,
) -> dict[str, Any]:
    """Build a structured inventory of discoverable tables, columns, semantics, and relationships."""
    res = result if isinstance(result, dict) else {}
    rows = [r for r in (res.get("rows") or []) if isinstance(r, dict)]
    res_columns = [str(c) for c in (res.get("columns") or (list(rows[0].keys()) if rows else []))]
    resolved_res_sem = column_semantics(res, question, history) if (rows or res_columns) else {}

    # Gather all connected sources
    sources_map: dict[str, dict[str, Any]] = {}
    if isinstance(schema, dict):
        for db_id, db_meta in (schema.get("sql", {}).get("databases") or {}).items():
            if isinstance(db_meta, dict):
                sources_map[str(db_id)] = {
                    "tables": db_meta.get("tables") or {},
                    "relationships": db_meta.get("relationships") or [],
                    "dialect": db_meta.get("dialect") or "sql",
                    "label": db_meta.get("label") or str(db_id),
                }
        for sheet_id, sheet_meta in (schema.get("excel") or {}).items():
            if isinstance(sheet_meta, dict):
                cols = sheet_meta.get("columns") or {}
                sources_map[str(sheet_id)] = {
                    "tables": {str(sheet_id): {"columns": cols}},
                    "relationships": [],
                    "dialect": "sqlite",
                    "label": str(sheet_id),
                }

    # Also incorporate source_schema directly attached to result
    active_source_id = str((res.get("analysis_context") or {}).get("source_id") or "")
    if not active_source_id:
        prov = res.get("provenance") or []
        if prov and isinstance(prov[0], dict) and prov[0].get("source_id"):
            active_source_id = str(prov[0]["source_id"])

    source_schema = res.get("source_schema")
    if isinstance(source_schema, dict) and source_schema.get("tables"):
        sid = active_source_id or "active_source"
        sources_map.setdefault(sid, {
            "tables": source_schema.get("tables") or {},
            "relationships": source_schema.get("relationships") or [],
            "dialect": res.get("dialect") or "sql",
            "label": sid,
        })
        active_source_id = sid

    if not active_source_id and len(sources_map) == 1:
        active_source_id = next(iter(sources_map.keys()))

    active_source = sources_map.get(active_source_id, {"tables": {}, "relationships": []})
    active_tables_meta: dict[str, dict] = active_source.get("tables") or {}
    relationships: list[dict] = active_source.get("relationships") or []

    queried_tables = _extract_queried_tables(
        res.get("sql"),
        res.get("dialect") or active_source.get("dialect"),
        set(active_tables_meta.keys()),
    )
    if not queried_tables and len(active_tables_meta) == 1:
        queried_tables = [next(iter(active_tables_meta.keys()))]

    # Identify FK-joinable neighbor tables in the active source
    joinable_tables: list[str] = []
    queried_set = set(queried_tables)
    for rel in relationships:
        if not isinstance(rel, dict):
            continue
        ft, tt = rel.get("from_table"), rel.get("to_table")
        if ft in queried_set and tt in active_tables_meta and tt not in queried_set and tt not in joinable_tables:
            joinable_tables.append(tt)
        elif tt in queried_set and ft in active_tables_meta and ft not in queried_set and ft not in joinable_tables:
            joinable_tables.append(ft)

    def _analyze_table(table_name: str, table_meta: dict, *, is_queried: bool) -> dict[str, Any]:
        fk_cols: set[str] = set()
        for rel in relationships:
            if isinstance(rel, dict) and rel.get("from_table") == table_name:
                fk_cols.update(str(c) for c in (rel.get("from_columns") or []))
        cols_meta = table_meta.get("columns") or {}
        metrics: list[dict[str, Any]] = []
        entities: list[dict[str, Any]] = []
        categories: list[dict[str, Any]] = []
        temporals: list[dict[str, Any]] = []
        identifiers: list[dict[str, Any]] = []
        for col_name, c_meta in cols_meta.items():
            if _internal_field(col_name) or _is_currency_meta_column(col_name):
                continue
            sample_vals = [r.get(col_name) for r in rows[:20] if col_name in r and r.get(col_name) is not None] if is_queried else None
            r_sem = resolved_res_sem.get(col_name) if is_queried else None
            info = _classify_schema_column(col_name, c_meta, fk_cols, r_sem, sample_vals)
            info["table"] = table_name
            kind = info["kind"]
            if kind == "metric":
                metrics.append(info)
            elif kind == "entity":
                entities.append(info)
            elif kind == "category":
                categories.append(info)
            elif kind == "temporal":
                temporals.append(info)
            elif kind == "identifier":
                identifiers.append(info)
        # If no explicit entity column matched _ENTITY_NAME_HINT_RE, promote first non-boolean category if table has multiple string cols
        if not entities and categories:
            non_bool = [c for c in categories if c.get("semantic_type") != "boolean" and not _CATEGORY_HINT_RE.search(_normalize_phrase(c["name"]))]
            if non_bool:
                promoted = non_bool[0]
                categories.remove(promoted)
                promoted["kind"] = "entity"
                entities.append(promoted)
        return {
            "table": table_name,
            "metrics": metrics,
            "entities": entities,
            "categories": categories,
            "temporals": temporals,
            "identifiers": identifiers,
        }

    analyzed_queried = [_analyze_table(t, active_tables_meta[t], is_queried=True) for t in queried_tables if t in active_tables_meta]
    analyzed_joinable = [_analyze_table(t, active_tables_meta[t], is_queried=False) for t in joinable_tables if t in active_tables_meta]

    # Also include result-level computed columns that may be SQL aliases not directly named in physical table columns
    known_metric_names = {m["name"].casefold() for tbl in analyzed_queried for m in tbl["metrics"]}
    known_dim_names = {
        d["name"].casefold()
        for tbl in analyzed_queried
        for group in ("entities", "categories", "temporals", "identifiers")
        for d in tbl[group]
    }
    result_metrics: list[dict[str, Any]] = []
    result_entities: list[dict[str, Any]] = []
    result_categories: list[dict[str, Any]] = []
    result_temporals: list[dict[str, Any]] = []
    for col in res_columns:
        if _internal_field(col) or _is_currency_meta_column(col):
            continue
        sample_vals = [r.get(col) for r in rows[:20] if r.get(col) is not None]
        info = _classify_schema_column(col, {}, set(), resolved_res_sem.get(col), sample_vals)
        info["table"] = queried_tables[0] if queried_tables else "result"
        if info["kind"] == "metric":
            result_metrics.append(info)
            if col.casefold() not in known_metric_names and analyzed_queried:
                analyzed_queried[0]["metrics"].append(info)
                known_metric_names.add(col.casefold())
        elif info["kind"] == "entity":
            result_entities.append(info)
        elif info["kind"] == "category":
            result_categories.append(info)
        elif info["kind"] == "temporal":
            result_temporals.append(info)

    # If no physical schema was supplied (e.g. unit test passing only rows/columns), build a virtual table from result columns
    if not analyzed_queried and (result_metrics or result_entities or result_categories or result_temporals):
        if not result_entities and result_categories:
            non_cat = [c for c in result_categories if not _CATEGORY_HINT_RE.search(_normalize_phrase(c["name"]))]
            if non_cat:
                promoted = non_cat[0]
                result_categories.remove(promoted)
                promoted["kind"] = "entity"
                result_entities.append(promoted)
        analyzed_queried = [{
            "table": queried_tables[0] if queried_tables else "records",
            "metrics": result_metrics,
            "entities": result_entities,
            "categories": result_categories,
            "temporals": result_temporals,
            "identifiers": [],
        }]

    # Collect all discoverable tokens across ALL connected sources (for validation grounding)
    all_metrics: list[dict[str, Any]] = []
    all_dimensions: list[dict[str, Any]] = []
    all_identifiers: list[dict[str, Any]] = []
    other_tables_summary: list[dict[str, Any]] = []

    for tbl in [*analyzed_queried, *analyzed_joinable]:
        all_metrics.extend(tbl["metrics"])
        all_dimensions.extend([*tbl["entities"], *tbl["categories"], *tbl["temporals"]])
        all_identifiers.extend(tbl["identifiers"])

    for sid, sdata in sources_map.items():
        for tname, tmeta in (sdata.get("tables") or {}).items():
            if sid == active_source_id and (tname in queried_set or tname in joinable_tables):
                continue
            analyzed_other = _analyze_table(tname, tmeta, is_queried=False)
            all_metrics.extend(analyzed_other["metrics"])
            all_dimensions.extend([*analyzed_other["entities"], *analyzed_other["categories"], *analyzed_other["temporals"]])
            all_identifiers.extend(analyzed_other["identifiers"])
            if analyzed_other["metrics"] or analyzed_other["entities"] or analyzed_other["categories"]:
                other_tables_summary.append({
                    "source": sdata.get("label") or sid,
                    "table": tname,
                    "metrics": [m["name"] for m in analyzed_other["metrics"][:5]],
                    "dimensions": [d["name"] for d in [*analyzed_other["entities"], *analyzed_other["categories"], *analyzed_other["temporals"]][:5]],
                })

    primary_table = analyzed_queried[0]["table"] if analyzed_queried else (queried_tables[0] if queried_tables else None)
    primary_entities = [e for tbl in analyzed_queried for e in tbl["entities"]] or result_entities
    primary_entity_col = primary_entities[0]["name"] if primary_entities else None

    return {
        "active_source_id": active_source_id,
        "primary_table": primary_table,
        "primary_entity_col": primary_entity_col,
        "entity_singular": _singular_entity_noun(primary_entity_col, primary_table),
        "entity_plural": _pluralize_phrase(_singular_entity_noun(primary_entity_col, primary_table)),
        "queried_tables": analyzed_queried,
        "joinable_tables": analyzed_joinable,
        "other_tables": other_tables_summary[:6],
        "result_metrics": result_metrics,
        "result_entities": result_entities,
        "result_categories": result_categories,
        "result_temporals": result_temporals,
        "all_metrics": all_metrics,
        "all_dimensions": all_dimensions,
        "all_identifiers": all_identifiers,
        "sources_count": len(sources_map),
    }


def compact_prompt_suggestion_context(
    schema_ctx: dict[str, Any],
    history: list[dict] | None = None,
) -> dict[str, Any]:
    """Return a token-compact summary for Qwen's ResultInterpreter JSON prompt."""
    prior_questions = [
        str(m.get("content", "")).strip()[:160]
        for m in (history or [])[-8:]
        if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content", "")).strip()
    ]
    queried_metrics = [
        {"field": m["name"], "semantic_type": m["semantic_type"], "role": m["role"]}
        for tbl in schema_ctx.get("queried_tables", [])
        for m in tbl.get("metrics", [])[:10]
    ]
    queried_dims = [
        {"field": d["name"], "kind": d["kind"]}
        for tbl in schema_ctx.get("queried_tables", [])
        for group in ("entities", "categories", "temporals")
        for d in tbl.get(group, [])[:10]
    ]
    joinable = [
        {
            "table": tbl["table"],
            "metrics": [m["name"] for m in tbl.get("metrics", [])[:5]],
            "dimensions": [d["name"] for group in ("entities", "categories", "temporals") for d in tbl.get(group, [])[:5]],
        }
        for tbl in schema_ctx.get("joinable_tables", [])[:4]
    ]
    return {
        "prior_questions": prior_questions[-5:],
        "entity": schema_ctx.get("entity_singular"),
        "available_metrics": queried_metrics[:12],
        "available_dimensions": queried_dims[:12],
        "joinable_tables": joinable,
        "other_tables": schema_ctx.get("other_tables", [])[:3],
    }


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", _normalize_phrase(text).casefold())
    return {w for w in words if len(w) > 1 and w not in _STOPWORDS}


def _is_too_similar(candidate: str, existing_questions: list[str]) -> bool:
    cand_norm = re.sub(r"[^a-z0-9\s]", "", candidate.casefold()).split()
    cand_joined = " ".join(cand_norm)
    if not cand_joined:
        return True
    cand_tokens = _content_tokens(candidate)
    for prev in existing_questions:
        prev_norm = " ".join(re.sub(r"[^a-z0-9\s]", "", str(prev).casefold()).split())
        if not prev_norm:
            continue
        if cand_joined == prev_norm or cand_joined in prev_norm or prev_norm in cand_joined:
            if abs(len(cand_norm) - len(prev_norm.split())) <= 2:
                return True
        prev_tokens = _content_tokens(prev)
        if cand_tokens and prev_tokens:
            union = cand_tokens | prev_tokens
            inter = cand_tokens & prev_tokens
            if len(inter) / len(union) >= 0.72:
                return True
    return False


def _suggestion_lens(text: str) -> str:
    low = text.casefold()
    if re.search(r"\b(?:compare|versus|vs\.?|against\s+other|difference\s+between)\b", low):
        return "comparison"
    if re.search(r"\b(?:top\s+\d+|bottom\s+\d+|highest|lowest|most|least|rank|ranking|best|worst|largest|smallest)\b", low):
        return "ranking"
    if re.search(r"\b(?:break\s*down|broken\s+down|grouped\s+by|across\s+(?!all\s+\w+\s*$)|by\s+(?:month|year|quarter|product|type|category|status|region|segment|department|channel))\b", low):
        return "breakdown"
    return "deeper"


def _schema_supports_candidate(candidate: str, schema_ctx: dict[str, Any], rows: list[dict]) -> bool:
    """Verify that a candidate question only references metrics, dimensions, and semantics present in schema."""
    all_metrics: list[dict[str, Any]] = schema_ctx.get("all_metrics") or []
    all_dims: list[dict[str, Any]] = schema_ctx.get("all_dimensions") or []
    all_ids: list[dict[str, Any]] = schema_ctx.get("all_identifiers") or []

    has_monetary = any(m.get("semantic_type") == "currency" for m in all_metrics)
    roles = {str(m.get("role", "")).casefold() for m in all_metrics}
    sem_types = {str(m.get("semantic_type", "")).casefold() for m in all_metrics}
    has_temporal = any(d.get("kind") == "temporal" for d in all_dims)

    # Build vocabulary of all real schema words (tables, columns, sample string values)
    vocab_words: set[str] = set()
    for item in [*all_metrics, *all_dims]:
        for tok in re.findall(r"[a-z0-9]+", _normalize_phrase(item["name"]).casefold()):
            vocab_words.add(tok)
            vocab_words.add(_singularize(tok))
        for tok in re.findall(r"[a-z0-9]+", _normalize_phrase(item.get("table", "")).casefold()):
            vocab_words.add(tok)
            vocab_words.add(_singularize(tok))
    for other in schema_ctx.get("other_tables") or []:
        for name in [other.get("table", ""), *(other.get("metrics") or []), *(other.get("dimensions") or [])]:
            for tok in re.findall(r"[a-z0-9]+", _normalize_phrase(name).casefold()):
                vocab_words.add(tok)
                vocab_words.add(_singularize(tok))
    for row in rows[:25]:
        for val in row.values():
            if isinstance(val, str) and len(val) <= 80:
                for tok in re.findall(r"[a-z0-9]+", val.casefold()):
                    vocab_words.add(tok)

    # 1. Never allow monetary analysis when no monetary metric exists in schema
    if not has_monetary and _MONETARY_CLAIM_WORDS_RE.search(candidate):
        return False

    # 2. Never aggregate, rank, or compare by identifier columns
    cand_norm = _normalize_phrase(candidate).casefold()
    for id_col in all_ids:
        id_phrase = _normalize_phrase(id_col["name"]).casefold()
        if id_phrase and re.search(
            rf"\b(?:total|sum|average|avg|highest|lowest|most|least|top|bottom|compare)\s+(?:of\s+)?{re.escape(id_phrase)}\b",
            cand_norm,
        ):
            return False

    # 3. Never attach monetary phrasing directly to a count-only column unless a monetary metric is also present and named
    count_only_phrases = [
        _normalize_phrase(m["name"]).casefold()
        for m in all_metrics
        if m.get("semantic_type") == "count"
    ]
    for c_phrase in count_only_phrases:
        if c_phrase and re.search(rf"\b(?:revenue|profit|cost|rupees?|dollars?|value)\s+(?:of|from)\s+{re.escape(c_phrase)}\b", cand_norm):
            return False

    # 4. Concept guards: check if specific business concepts are supported by schema columns
    for concept, pattern in _CONCEPT_GUARDS:
        if not pattern.search(candidate):
            continue
        if concept == "profit":
            if "profit" not in roles and "profit" not in vocab_words and not ("revenue" in roles and "cost" in roles):
                return False
        elif concept == "loss":
            if "loss" not in roles and "profit" not in roles and "loss" not in vocab_words and not ("revenue" in roles and "cost" in roles):
                return False
        elif concept == "revenue":
            if "revenue" not in roles and not any(w in vocab_words for w in ("revenue", "sales", "turnover", "income", "amount", "gmv")):
                return False
        elif concept == "cost":
            if "cost" not in roles and not any(w in vocab_words for w in ("cost", "expense", "expenditure", "spend", "budget", "cogs")):
                return False
        elif concept == "margin":
            if "percentage" not in sem_types and "percentage_fraction" not in sem_types and "margin" not in vocab_words and not ("profit" in roles and "revenue" in roles):
                return False
        elif concept in {"discount", "tax", "salary"}:
            if not any(_singularize(w) in vocab_words or w in vocab_words for w in pattern.findall(candidate.casefold())):
                return False
        elif concept == "temporal":
            if not has_temporal:
                return False

    # 5. Dimension guard: if candidate asks "by <dimension>" or "across <dimension>", check discoverability
    generic_safe_nouns = {"all", "other", "top", "bottom", "record", "records", "row", "rows", "group", "groups", "item", "items", "value", "values"}
    ent_sing = str(schema_ctx.get("entity_singular") or "").casefold()
    ent_plur = str(schema_ctx.get("entity_plural") or "").casefold()
    for match in _DIMENSION_NOUN_GUARD_RE.finditer(candidate):
        dim_phrase = _normalize_phrase(match.group(1)).casefold().strip()
        dim_tokens = [w for w in dim_phrase.split() if w not in _STOPWORDS and w not in generic_safe_nouns]
        if not dim_tokens:
            continue
        if dim_phrase in {ent_sing, ent_plur}:
            continue
        if not any(tok in vocab_words or _singularize(tok) in vocab_words for tok in dim_tokens):
            return False

    return True


def _clean_candidate_text(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    text = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", raw.strip())
    text = " ".join(text.split()).strip("\"'` ")
    if len(text) < 10 or len(text) > 115:
        return None
    if "```" in text or "\n" in text or _INTERNAL_JARGON_RE.search(text):
        return None
    if re.match(r"^(?:select|with|insert|update|delete|from|where)\b", text, re.I):
        return None
    # Capitalize first character cleanly
    text = text[0].upper() + text[1:]
    if text[-1] not in ".?!":
        if re.match(r"^(?:which|what|who|how|where|when|why|is|are|did|do|does|can)\b", text, re.I):
            text += "?"
        else:
            text += "."
    return text


_GENERIC_BOILERPLATE_RE = re.compile(
    r"^(?:"
    r"should\s+i\s+retry\s+this\s+analysis\??|"
    r"would\s+you\s+like\s+to\s+(?:examine\s+another\s+metric|try\s+a\s+different\s+date\s+range|try\s+a\s+simpler\s+breakdown)\??|"
    r"refresh\s+(?:this|the\s+active)\s+dashboard\.?|"
    r"add\s+a\s+date\s+filter\s+to\s+this\s+dashboard\.?|"
    r"explain\s+the\s+key\s+trend\s+in\s+this\s+dashboard\.?|"
    r"summarize\s+the\s+key\s+takeaways\s+from\s+this\s+dashboard\.?|"
    r"summarize\s+the\s+tables\s+and\s+columns\s+available\s+in\s+my\s+data\.?"
    r")$",
    re.I,
)


def _is_generic_boilerplate(text: str) -> bool:
    return bool(_GENERIC_BOILERPLATE_RE.match((text or "").strip()))


def _is_contextually_anchored(
    candidate: str,
    *,
    question: str,
    schema_ctx: dict[str, Any],
    rows: list[dict],
    dashboard_context: dict[str, Any] | None = None,
) -> bool:
    """Require every follow-up to reference at least one real metric, dimension, entity, dashboard, or question term."""
    cand_tokens = _content_tokens(candidate)
    if not cand_tokens:
        return False

    anchor_tokens: set[str] = set(_content_tokens(question))
    for item in [
        *(schema_ctx.get("all_metrics") or []),
        *(schema_ctx.get("all_dimensions") or []),
    ]:
        anchor_tokens.update(_content_tokens(item.get("label") or item.get("name") or ""))
        anchor_tokens.update(_content_tokens(item.get("name") or ""))
    ent_sing = str(schema_ctx.get("entity_singular") or "")
    ent_plur = str(schema_ctx.get("entity_plural") or "")
    if ent_sing and ent_sing.casefold() != "record":
        anchor_tokens.update(_content_tokens(ent_sing))
    if ent_plur and ent_plur.casefold() != "records":
        anchor_tokens.update(_content_tokens(ent_plur))
    for row in rows[:20]:
        for val in row.values():
            if isinstance(val, str) and 2 <= len(val) <= 80:
                anchor_tokens.update(_content_tokens(val))
    if isinstance(dashboard_context, dict):
        anchor_tokens.update(_content_tokens(str(dashboard_context.get("title") or "")))
        for w in (dashboard_context.get("widgets") or [])[:12]:
            if isinstance(w, dict):
                anchor_tokens.update(_content_tokens(str(w.get("title") or "")))
                for col in (w.get("columns") or [])[:8]:
                    anchor_tokens.update(_content_tokens(_human_col(str(col))))

    if not anchor_tokens:
        return False
    return bool(cand_tokens & anchor_tokens)


def validate_follow_up_suggestions(
    candidates: list[Any] | None,
    *,
    question: str,
    history: list[dict] | None,
    schema_ctx: dict[str, Any],
    rows: list[dict],
    dashboard_context: dict[str, Any] | None = None,
    max_suggestions: int = 4,
) -> list[str]:
    """Filter model-proposed or synthesized suggestions for grounding, non-repetition, and diversity."""
    if not candidates:
        return []
    prior_user_questions = [
        str(m.get("content", "")).strip()
        for m in (history or [])
        if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content", "")).strip()
    ]
    seen_questions = [*prior_user_questions, question]
    accepted: list[str] = []
    lens_counts: dict[str, int] = {}

    for raw in candidates:
        cleaned = _clean_candidate_text(raw)
        if not cleaned:
            continue
        if _is_generic_boilerplate(cleaned):
            continue
        if _is_too_similar(cleaned, [*seen_questions, *accepted]):
            continue
        if not _schema_supports_candidate(cleaned, schema_ctx, rows):
            continue
        if not _is_contextually_anchored(
            cleaned,
            question=question,
            schema_ctx=schema_ctx,
            rows=rows,
            dashboard_context=dashboard_context,
        ):
            continue
        lens = _suggestion_lens(cleaned)
        if lens_counts.get(lens, 0) >= 2 and len(candidates) > max_suggestions:
            continue
        accepted.append(cleaned)
        lens_counts[lens] = lens_counts.get(lens, 0) + 1
        if len(accepted) >= max_suggestions:
            break
    return accepted


def _detect_focused_entity(
    question: str,
    result: dict,
    schema_ctx: dict[str, Any],
    history: list[dict] | None = None,
) -> str | None:
    """Detect if the current question/result focuses on a single named entity."""
    rows = [r for r in (result.get("rows") or []) if isinstance(r, dict)]
    entity_cols = [
        d["name"]
        for tbl in schema_ctx.get("queried_tables", [])
        for d in tbl.get("entities", [])
    ] + [d["name"] for d in schema_ctx.get("result_entities", [])]

    # 1. Single-row or uniform-entity result where the entity value matches question or SQL parameters
    params = (result.get("analysis_context") or {}).get("parameters") or []
    str_params = [str(p).strip() for p in params if isinstance(p, str) and 1 < len(str(p).strip()) <= 70]

    if rows:
        for col in [*entity_cols, *list(rows[0].keys())]:
            vals = {str(r[col]).strip() for r in rows if isinstance(r.get(col), str) and str(r[col]).strip()}
            if len(vals) == 1:
                only_val = next(iter(vals))
                if 1 < len(only_val) <= 70 and not _is_number(only_val):
                    if only_val.casefold() in question.casefold() or any(only_val.casefold() == p.casefold() for p in str_params):
                        return only_val
                    if len(rows) == 1 and col in entity_cols:
                        return only_val

    if len(str_params) == 1:
        cand = str_params[0]
        if not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", cand):
            return cand

    extracted = _question_entity(question)
    if extracted and len(extracted) <= 70:
        return extracted

    # If question uses anaphora ("its", "this project"), check previous turn's entity
    if history and re.search(r"\b(?:its|this|that)\b", question, re.I):
        for msg in reversed(history):
            if msg.get("role") == "user" and msg.get("content"):
                prev_ent = _question_entity(str(msg["content"]))
                if prev_ent:
                    return prev_ent
    return None


def _metric_verb(metric: dict[str, Any], *, plural_subject: bool = False) -> str:
    sem = metric.get("semantic_type")
    role = metric.get("role")
    if sem == "currency":
        if role == "cost":
            return "have" if plural_subject else "had"
        return "generated"
    if sem == "count":
        return "have" if plural_subject else "had"
    return "recorded"


def _metric_priority(metric: dict[str, Any]) -> int:
    role = metric.get("role", "")
    sem = metric.get("semantic_type", "")
    if role == "profit":
        return 0
    if role == "revenue":
        return 1
    if role == "cost":
        return 2
    if sem == "currency":
        return 3
    if sem == "count":
        return 4
    if sem in {"percentage", "percentage_fraction", "ratio"}:
        return 5
    return 6


def _metric_matches_question(metric: dict[str, Any], question: str) -> bool:
    q_norm = _normalize_phrase(question).casefold()
    m_norm = _normalize_phrase(metric["name"]).casefold()
    if m_norm and m_norm in q_norm:
        return True
    role = metric.get("role", "")
    sem = metric.get("semantic_type", "")
    q_no_sales_count = re.sub(r"\b(?:number\s+of|num\s+of|count\s+of|how\s+many)\s+sales\b", " ", q_norm)
    if role == "profit" and re.search(r"\b(?:profit|profits|profitability|net\s+income|earnings)\b", q_norm):
        return True
    if role == "cost" and re.search(r"\b(?:cost|costs|expense|expenses|expenditure|spend|spending|budget)\b", q_norm):
        return True
    if role == "revenue" and re.search(r"\b(?:revenue|revenues|turnover|sales\s+value|sales\s+amount)\b", q_no_sales_count):
        return True
    if sem == "count" and "sales" in m_norm and re.search(r"\b(?:number\s+of\s+sales|sales\s+count|sales\s+performance|how\s+many\s+sales)\b", q_norm):
        return True
    m_tokens = [t for t in m_norm.split() if t not in _STOPWORDS and t not in {"total", "estimated", "net", "gross", "avg", "average", "number", "count"}]
    return bool(m_tokens and all(t in q_norm for t in m_tokens))


def _format_entity_metric_question(entity: str, metric: dict[str, Any]) -> str:
    label = metric["label"]
    sem = metric.get("semantic_type")
    role = metric.get("role")
    if sem == "currency":
        if role == "revenue" and "value" not in label:
            return f"How much {label} did {entity} generate?"
        if role == "profit":
            return f"How much {label} did {entity} generate?"
        if role == "cost":
            return f"What was the {label} for {entity}?"
        return f"What was the {label} for {entity}?"
    if sem == "count":
        unit = metric.get("unit")
        if unit and f"number of {unit}" == label:
            return f"How many {unit} did {entity} record?"
        return f"What was the {label} for {entity}?"
    return f"What was the {label} for {entity}?"


def _synthesize_candidates(
    question: str,
    result: dict,
    schema_ctx: dict[str, Any],
    history: list[dict] | None = None,
) -> list[str]:
    """Synthesize diverse, schema-grounded analyst follow-up questions."""
    queried_tables = schema_ctx.get("queried_tables") or []
    joinable_tables = schema_ctx.get("joinable_tables") or []

    table_metrics = sorted(
        [m for tbl in queried_tables for m in tbl.get("metrics", [])],
        key=_metric_priority,
    )
    # Deduplicate metrics by casefolded name
    dedup_metrics: list[dict[str, Any]] = []
    seen_m: set[str] = set()
    for m in [*table_metrics, *(schema_ctx.get("result_metrics") or [])]:
        key = m["name"].casefold()
        if key not in seen_m:
            seen_m.add(key)
            dedup_metrics.append(m)

    categories: list[dict[str, Any]] = []
    seen_c: set[str] = set()
    for c in [
        *(c for tbl in queried_tables for c in tbl.get("categories", [])),
        *(schema_ctx.get("result_categories") or []),
    ]:
        if c["name"].casefold() not in seen_c and c.get("semantic_type") != "boolean":
            seen_c.add(c["name"].casefold())
            categories.append(c)

    temporals: list[dict[str, Any]] = []
    seen_t: set[str] = set()
    for t in [
        *(t for tbl in queried_tables for t in tbl.get("temporals", [])),
        *(schema_ctx.get("result_temporals") or []),
    ]:
        if t["name"].casefold() not in seen_t:
            seen_t.add(t["name"].casefold())
            temporals.append(t)

    ent_sing = schema_ctx.get("entity_singular") or "record"
    ent_plur = schema_ctx.get("entity_plural") or "records"
    total_rows = int(result.get("total_row_count") or result.get("row_count") or len(result.get("rows") or []))

    # Handle pure metadata / schema listing queries
    if result.get("metadata") or re.search(r"\b(?:list\s+the\s+tables|tables\s+and\s+columns|structure\s+of\s+my\s+current\s+data)\b", question, re.I):
        starters: list[str] = []
        all_m = sorted(schema_ctx.get("all_metrics") or [], key=_metric_priority)
        all_d = schema_ctx.get("all_dimensions") or []
        if all_m and ent_plur != "records":
            m0 = all_m[0]
            starters.append(f"Compare {m0['label']} across all {ent_plur}.")
            starters.append(f"Which {ent_sing} {_metric_verb(m0)} the highest {m0['label']}?")
        if len(all_m) >= 2 and ent_plur != "records":
            starters.append(f"Compare {all_m[0]['label']} and {all_m[1]['label']} across {ent_plur}.")
        if all_m and all_d:
            cat_d = next((d for d in all_d if d.get("kind") == "category"), all_d[0])
            starters.append(f"Break down {all_m[0]['label']} by {cat_d['label']}.")
        return starters

    focused_entity = _detect_focused_entity(question, result, schema_ctx, history)
    asked_metrics = [m for m in dedup_metrics if _metric_matches_question(m, question)]
    unexplored_metrics = [m for m in dedup_metrics if m not in asked_metrics]

    prior_text = " ".join(
        str(m.get("content", ""))
        for m in (history or [])
        if isinstance(m, dict) and m.get("role") == "user"
    ).casefold()
    unexplored_In_conv = [
        m for m in unexplored_metrics
        if _normalize_phrase(m["name"]).casefold() not in prior_text
    ] or unexplored_metrics

    candidates: list[str] = []
    q_low = question.casefold()

    # CASE 1: Focused on a single specific entity (e.g., "How much profit did we make from Magnolia Crest?")
    if focused_entity and (asked_metrics or dedup_metrics):
        focus_m = asked_metrics[0] if asked_metrics else dedup_metrics[0]
        # 1. Deeper investigation: sibling metrics for the same entity
        for sib in unexplored_In_conv[:2]:
            candidates.append(_format_entity_metric_question(focused_entity, sib))
        # 2. Peer comparison
        candidates.append(f"Compare {focused_entity}'s {focus_m['label']} with other {ent_plur}.")
        # 3. Global ranking on the current metric
        candidates.append(f"Which {ent_sing} {_metric_verb(focus_m)} the highest {focus_m['label']}?")
        # 4. Additional exploration (lowest / top 5 / breakdown)
        if categories:
            candidates.append(f"Compare {focus_m['label']} across {_pluralize_phrase(categories[0]['label'])}.")
        if len(unexplored_In_conv) >= 3:
            candidates.append(_format_entity_metric_question(focused_entity, unexplored_In_conv[2]))
        candidates.append(f"Show the top 5 {ent_plur} by {focus_m['label']}.")
        return candidates

    is_detail_overview = (
        not asked_metrics
        or bool(re.search(r"\b(?:all\s+.+?\s+details|details\b|overview|records\s+from|show\s+all|list\s+all)\b", q_low))
    )
    asks_sales_broadly = bool(re.search(r"\bsales\s+performance\b|\bsales\b", q_low)) and not bool(
        re.search(r"\b(?:number\s+of\s+sales|sales\s+value|sales\s+revenue)\b", q_low)
    )

    # Special care when user asks broadly about "sales performance" and schema has both a count of sales AND monetary revenue/sales
    if asks_sales_broadly:
        count_m = next((m for m in dedup_metrics if m.get("semantic_type") == "count"), None)
        rev_m = next((m for m in dedup_metrics if m.get("role") == "revenue" or m.get("semantic_type") == "currency"), None)
        if count_m:
            candidates.append(f"Which {ent_sing} had the highest {count_m['label']}?")
        if rev_m:
            candidates.append(f"Which {ent_sing} {_metric_verb(rev_m)} the highest {rev_m['label']}?")
        if categories and (count_m or rev_m):
            target_m = count_m or rev_m
            candidates.append(f"Compare {target_m['label']} across {_pluralize_phrase(categories[0]['label'])}.")
        if count_m:
            candidates.append(f"Show the average {count_m['label']} per {ent_sing}.")
        elif rev_m:
            candidates.append(f"Show the average {rev_m['label']} per {ent_sing}.")

    # CASE 2: Broad detail / overview listing (e.g., "Show me all project's details.")
    if is_detail_overview and dedup_metrics:
        m_primary = dedup_metrics[0]
        m_secondary = next((m for m in dedup_metrics[1:] if m.get("semantic_type") == "currency"), dedup_metrics[1] if len(dedup_metrics) > 1 else None)
        m_count = next((m for m in dedup_metrics if m.get("semantic_type") == "count" and m is not m_primary), None)

        candidates.append(
            f"Which {ent_plur} {_metric_verb(m_primary, plural_subject=True)} the highest and lowest {m_primary['label']}?"
        )
        if m_secondary:
            candidates.append(f"Compare {m_secondary['label']} across all {ent_plur}.")
        else:
            candidates.append(f"Compare {m_primary['label']} across all {ent_plur}.")

        if total_rows >= 8:
            candidates.append(f"Show the top 5 and bottom 5 {ent_plur} by {m_primary['label']}.")
        elif total_rows >= 4:
            candidates.append(f"Show the top 5 {ent_plur} by {m_primary['label']}.")

        if m_count:
            candidates.append(f"Which {ent_plur} have the highest {m_count['label']}?")
        if categories:
            candidates.append(f"Break down {m_primary['label']} by {categories[0]['label']}.")
        if temporals:
            candidates.append(f"How does {m_primary['label']} vary by {temporals[0]['label']}?")

    # CASE 3: Metric-focused grouped, ranking, or aggregate query (e.g., "Show me total revenue by project.")
    elif dedup_metrics:
        focus_m = asked_metrics[0] if asked_metrics else dedup_metrics[0]
        already_highest = bool(re.search(r"\b(?:highest|most|top\s+1\b|maximum|best)\b", q_low))
        already_lowest = bool(re.search(r"\b(?:lowest|least|bottom\s+1\b|minimum|worst)\b", q_low))
        already_top_n = bool(re.search(r"\b(?:top\s+\d+|bottom\s+\d+)\b", q_low))

        if not already_highest:
            candidates.append(f"Which {ent_sing} {_metric_verb(focus_m)} the highest {focus_m['label']}?")
        if not already_lowest:
            candidates.append(f"Which {ent_sing} {_metric_verb(focus_m)} the lowest {focus_m['label']}?")

        # Cross-metric comparison with an unexplored compatible metric
        same_kind_sib = next(
            (m for m in unexplored_In_conv if m.get("semantic_type") == focus_m.get("semantic_type")),
            unexplored_In_conv[0] if unexplored_In_conv else None,
        )
        if same_kind_sib:
            if same_kind_sib.get("semantic_type") == focus_m.get("semantic_type"):
                candidates.append(f"Compare {focus_m['label']} and {same_kind_sib['label']} across {ent_plur}.")
            else:
                candidates.append(f"Which {ent_sing} {_metric_verb(same_kind_sib)} the highest {same_kind_sib['label']}?")

        if not already_top_n and total_rows >= 5:
            candidates.append(f"Show the top 5 {ent_plur} by {focus_m['label']}.")

        if categories:
            unasked_cat = next(
                (c for c in categories if _normalize_phrase(c["name"]).casefold() not in q_low),
                None,
            )
            if unasked_cat:
                candidates.append(f"Compare {focus_m['label']} across {_pluralize_phrase(unasked_cat['label'])}.")

        if temporals:
            unasked_temp = next(
                (t for t in temporals if _normalize_phrase(t["name"]).casefold() not in q_low),
                None,
            )
            if unasked_temp:
                candidates.append(f"Show {focus_m['label']} broken down by {unasked_temp['label']}.")

        if "average" not in q_low and "avg" not in q_low:
            candidates.append(f"Show the average {focus_m['label']} per {ent_sing}.")

    # CASE 4: Dimension/count-only table with no numeric metrics at all
    else:
        for cat in categories[:3]:
            candidates.append(f"How many {ent_plur} are in each {cat['label']}?")
        if temporals:
            candidates.append(f"Show the count of {ent_plur} by {temporals[0]['label']}.")

    # Also offer verified joinable neighbor exploration if we still need variety
    for j_tbl in joinable_tables[:2]:
        j_metrics = sorted(j_tbl.get("metrics") or [], key=_metric_priority)
        if j_metrics:
            jm = j_metrics[0]
            candidates.append(f"Compare {jm['label']} across {ent_plur}.")

    return candidates


DEFAULT_RECOVERY_SUGGESTIONS: tuple[str, ...] = ()


def generate_recovery_follow_up_suggestions(
    question: str = "",
    *,
    error_category: str = "internal",
    has_dashboard: bool = False,
    dashboard_title: str = "",
    max_suggestions: int = 3,
) -> list[str]:
    """Return only genuinely contextual recovery suggestions; never invent generic filler."""
    _ = (question, error_category, has_dashboard, dashboard_title, max_suggestions)
    return []


def generate_dashboard_follow_up_suggestions(
    dashboard: dict[str, Any] | None,
    *,
    question: str = "",
    history: list[dict] | None = None,
    targets: list[dict[str, Any]] | None = None,
    active_filters: list[dict[str, Any]] | None = None,
    max_suggestions: int = 4,
) -> list[str]:
    """Generate contextual analytical follow-ups strictly from the active dashboard's real widgets, metrics, and data."""
    if not isinstance(dashboard, dict):
        return []

    title = str(dashboard.get("title") or "").strip()
    widgets = [w for w in (targets or dashboard.get("widgets") or []) if isinstance(w, dict)]
    if not title and not widgets:
        return []

    prior_user_questions = [
        str(m.get("content", "")).strip()
        for m in (history or [])
        if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content", "")).strip()
    ]
    seen_questions = [q for q in [*prior_user_questions, question] if q]

    # Collect real widget titles, dimensions, metrics, and top entities from hydrated rows
    chart_or_table_widgets = [
        w for w in widgets
        if str(w.get("type") or "").lower() not in {"kpi", "kpi_card", "metric"}
    ]
    kpi_widgets = [
        w for w in widgets
        if str(w.get("type") or "").lower() in {"kpi", "kpi_card", "metric"}
    ]

    dim_labels: list[str] = []
    metric_labels: list[str] = []
    top_entity: tuple[str, str] | None = None  # (entity_value, metric_label)

    for w in [*chart_or_table_widgets, *kpi_widgets]:
        cols = [str(c) for c in (w.get("columns") or []) if c]
        rows = [r for r in (w.get("display_rows") or w.get("rows") or []) if isinstance(r, dict)]
        if not cols and rows:
            cols = [str(k) for k in rows[0].keys()]
        w_dim: str | None = None
        w_metric: str | None = None
        for col in cols:
            if not rows:
                continue
            sample_vals = [r.get(col) for r in rows[:10] if r.get(col) is not None]
            if not sample_vals:
                continue
            is_num = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample_vals)
            human = _human_col(col)
            if not human:
                continue
            if is_num:
                if not re.search(r"\b(?:id|code|zip|phone|year)\b", human, re.I):
                    if w_metric is None:
                        w_metric = human
                    if human.casefold() not in {m.casefold() for m in metric_labels}:
                        metric_labels.append(human)
            else:
                if w_dim is None:
                    w_dim = human
                if human.casefold() not in {d.casefold() for d in dim_labels}:
                    dim_labels.append(human)
        if top_entity is None and w_dim and w_metric and rows:
            first_dim_col = next((c for c in cols if _human_col(c) == w_dim), None)
            if first_dim_col:
                val = rows[0].get(first_dim_col)
                if isinstance(val, str) and 2 <= len(val.strip()) <= 60:
                    top_entity = (val.strip(), w_metric)

    filter_suffix = ""
    if active_filters:
        f_parts = []
        for f in active_filters[:2]:
            lbl = str(f.get("label") or f.get("column") or "").strip()
            val = f.get("value")
            if lbl and val not in (None, "", []):
                f_parts.append(f"{lbl} = {val}")
        if f_parts:
            filter_suffix = f" ({', '.join(f_parts)})"

    dash_ref = f" in {title}" if title else ""
    raw_candidates: list[str] = []

    if metric_labels and dim_labels:
        m0 = metric_labels[0]
        d0 = dim_labels[0]
        raw_candidates.append(f"Which {d0} contributes the most to {m0}{dash_ref}{filter_suffix}?")
        raw_candidates.append(f"Compare the top 5 and bottom 5 {_pluralize_phrase(d0)} by {m0}{dash_ref}.")
        if len(metric_labels) >= 2:
            raw_candidates.append(f"Compare {m0} and {metric_labels[1]} across {_pluralize_phrase(d0)}{dash_ref}.")
        if len(dim_labels) >= 2:
            raw_candidates.append(f"Break down {m0} by {dim_labels[1]}{dash_ref}.")
    if top_entity:
        ent_val, ent_metric = top_entity
        raw_candidates.append(f"Show a deeper breakdown for {ent_val} on {ent_metric}{dash_ref}.")

    for w in chart_or_table_widgets[:3]:
        wt = str(w.get("title") or "").strip()
        if wt and len(wt) <= 65:
            raw_candidates.append(f"Explain the main drivers behind {wt}{dash_ref}.")

    if not raw_candidates and kpi_widgets:
        for kw in kpi_widgets[:2]:
            kt = str(kw.get("title") or "").strip()
            if kt and len(kt) <= 65:
                raw_candidates.append(f"What are the main drivers of {kt}{dash_ref}?")

    accepted: list[str] = []
    for raw in raw_candidates:
        cleaned = _clean_candidate_text(raw)
        if not cleaned or _is_generic_boilerplate(cleaned):
            continue
        if _is_too_similar(cleaned, [*seen_questions, *accepted]):
            continue
        accepted.append(cleaned)
        if len(accepted) >= max_suggestions:
            break
    return accepted


def generate_follow_up_suggestions(
    question: str,
    answer: str = "",
    result: dict | None = None,
    *,
    schema: dict | None = None,
    history: list[dict] | None = None,
    model_candidates: list[Any] | None = None,
    dashboard_context: dict[str, Any] | None = None,
    max_suggestions: int = 4,
) -> list[str]:
    """Produce context-aware, schema-verified, diverse follow-up suggestions (or fewer/none if ungrounded)."""
    if not isinstance(result, dict):
        return []
    if result.get("error") or result.get("clarification"):
        return []
    verification_status = str((result.get("verification") or {}).get("status") or "").upper()
    if verification_status in {"INVALID", "UNRESOLVED"}:
        return []
    metric_state = str((result.get("metric_resolution") or {}).get("state") or "").upper()
    if metric_state in {"UNSUPPORTED", "AMBIGUOUS"}:
        return []

    dash_ctx = dashboard_context or (result.get("dashboard") if isinstance(result.get("dashboard"), dict) else None)
    rows = [r for r in (result.get("rows") or []) if isinstance(r, dict)]
    schema_ctx = build_suggestion_schema_context(result, schema, question, history)

    # 1. Validate model-generated suggestions (from Qwen ResultInterpreter) first
    validated = validate_follow_up_suggestions(
        model_candidates,
        question=question,
        history=history,
        schema_ctx=schema_ctx,
        rows=rows,
        dashboard_context=dash_ctx,
        max_suggestions=max_suggestions,
    )

    if len(validated) >= 3:
        return validated[:max_suggestions]

    # 2. Synthesize schema-grounded analyst suggestions to complete a diverse set of up to 4
    synthesized = _synthesize_candidates(question, result, schema_ctx, history)
    if isinstance(dash_ctx, dict):
        dash_suggestions = generate_dashboard_follow_up_suggestions(
            dash_ctx,
            question=question,
            history=history,
            max_suggestions=max_suggestions,
        )
        combined_raw = [*validated, *dash_suggestions, *synthesized]
    else:
        combined_raw = [*validated, *synthesized]

    completed = validate_follow_up_suggestions(
        combined_raw,
        question=question,
        history=history,
        schema_ctx=schema_ctx,
        rows=rows,
        dashboard_context=dash_ctx,
        max_suggestions=max_suggestions,
    )
    return completed[:max_suggestions]
