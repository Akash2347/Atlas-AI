"""Schema-grounded evidence for retrying an invalid model-generated SELECT.

No table, column, metric, source, or value names are assumed.  Everything comes
from the current live schema and the SQL AST of the failed query.  This module
never changes the SQL or guesses a JOIN.
"""
from __future__ import annotations

import json
from typing import Any

from security.sql_reference_errors import SQLReferenceError
from security.sql_validator import sql_for_parsing
from sqlglot import exp, parse_one

from agent.sql_identifier_repair import resolve_sql_dialect


def _column_names(table_meta: dict) -> dict[str, str]:
    raw = table_meta.get("columns") or {}
    if isinstance(raw, dict):
        return {str(name).casefold(): str(name) for name in raw}
    return {str(item.get("name")).casefold(): str(item.get("name"))
            for item in raw if isinstance(item, dict) and item.get("name")}


def build_repair_evidence(
    *, sql: str, schema: dict, dialect: str, error: Exception,
    explicit_table: str | None = None, max_tables: int = 8,
) -> dict[str, Any]:
    """Return bounded, verified column coverage and FK evidence for a retry.

    A high-coverage table is a *candidate*, not proof of business semantics.
    If an explicitly requested table lacks columns, don't silently ignore it.
    """
    tables = (schema or {}).get("tables") or {}
    if not tables:
        return {"reason": "No verified table metadata available"}

    identifiers: dict[str, str] = {}
    original_tables: list[str] = []
    try:
        parameter_style = str(schema.get("parameter_style") or
                              ("named" if ":p0" in sql else "format"))
        tree = parse_one(sql_for_parsing(sql, parameter_style),
                         read=resolve_sql_dialect(dialect))
        if tree is not None:
            for col in tree.find_all(exp.Column):
                if col.name and not col.is_star:
                    identifiers.setdefault(col.name.casefold(), col.name)
            for table in tree.find_all(exp.Table):
                table_name = f"{table.db}.{table.name}" if table.db else table.name
                if table_name not in original_tables:
                    original_tables.append(table_name)
    except Exception:
        # The validator's diagnostic still provides an identifier when SQL
        # cannot be parsed. Never treat parse failure as schema evidence.
        pass

    if isinstance(error, SQLReferenceError) and error.kind in {"unknown_column", "ambiguous_column"}:
        identifiers.setdefault(error.identifier.casefold(), error.identifier)

    needed = set(identifiers)
    candidates = []
    for table_name, table_meta in tables.items():
        if not isinstance(table_meta, dict):
            continue
        names = _column_names(table_meta)
        matched = needed & names.keys()
        if needed and not matched and str(table_name) not in original_tables and str(table_name) != explicit_table:
            continue
        missing = needed - names.keys()
        covers_all = bool(needed) and not missing
        score = 10 * len(matched) - 12 * len(missing)
        if covers_all:
            score += 50
        if str(table_name) in original_tables:
            score += 2
        if str(table_name) == explicit_table:
            score += 3
        candidates.append((score, str(table_name), {
            "table": str(table_name),
            "verified_columns": list(names.values())[:100],
            "matched_identifiers": [names[name] for name in sorted(matched)],
            "missing_identifiers": [identifiers[name] for name in sorted(missing)],
            "covers_all_referenced_identifiers": covers_all,
        }))

    candidates.sort(key=lambda row: (-row[0], row[1].casefold()))
    chosen = [row[2] for row in candidates[:max_tables]]
    # An explicitly requested table must remain visible even if not top-ranked.
    if explicit_table in tables and all(item["table"] != explicit_table for item in chosen):
        for _, name, item in candidates:
            if name == explicit_table:
                chosen = (chosen[:max_tables-1] + [item]) if max_tables > 0 else [item]
                break

    shown = {item["table"] for item in chosen}
    joins = []
    for rel in (schema.get("relationships") or []):
        if not isinstance(rel, dict):
            continue
        source, target = rel.get("from_table"), rel.get("to_table")
        source_columns, target_columns = rel.get("from_columns"), rel.get("to_columns")
        if (source in shown and target in shown and isinstance(source_columns, list)
                and isinstance(target_columns, list) and source_columns and
                len(source_columns) == len(target_columns)):
            joins.append({"from_table": source, "from_columns": source_columns,
                          "to_table": target, "to_columns": target_columns})
        if len(joins) >= 16:
            break

    return {
        "error_category": getattr(error, "kind", type(error).__name__),
        "invalid_identifier": getattr(error, "identifier", None),
        "original_sql_tables": original_tables[:12],
        "referenced_identifiers": list(identifiers.values())[:35],
        "explicitly_requested_table": explicit_table,
        "candidate_tables_from_live_schema": chosen,
        "verified_fk_edges_between_candidates": joins,
        "instructions": (
            "Candidate ranking is based on identifier coverage, NOT business semantics. "
            "Check that the chosen source actually represents the requested metric and "
            "grain. A column existing in another table does not make it available in "
            "the current FROM scope. Prefer a verified single table that supplies all "
            "needed measures and dimensions. If multiple tables are necessary, use "
            "only verified FK paths and protect aggregation from fanout. Preserve "
            "an explicitly requested table or ask for clarification if it cannot "
            "answer the request. Do not invent columns, joins, or metric definitions."
        ),
    }


def repair_evidence_text(**kwargs) -> str:
    return json.dumps(build_repair_evidence(**kwargs), ensure_ascii=False, default=str)
