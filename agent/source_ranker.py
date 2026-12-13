"""Dynamic, table-level source ranking for Atlas AI.

Ranks live SQL tables and spreadsheet sheets from inspected metadata and (where
available) parameterized exact-value evidence. Never embeds dataset-specific
identifiers or values. Does not execute generated SQL or infer relationships.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

from agent.value_routing import extract_entities

LOG = logging.getLogger("atlas.routing")

# Natural-language function words, NOT dataset/column/table identifiers.
_COMMON = frozenset({
    "a", "an", "the", "and", "or", "to", "of", "for", "from", "in", "on",
    "at", "by", "with", "is", "are", "was", "were", "be", "been", "as",
    "that", "this", "those", "these", "it", "its", "me", "my", "i", "we",
    "show", "give", "get", "find", "tell", "what", "which", "who", "where",
    "how", "do", "does", "can", "could", "would", "please", "between", "vs",
    "versus", "than", "each", "every", "all", "per", "both", "same", "their",
    "them", "then", "there", "about", "using", "use", "into", "over", "under",
})
_TEXT = re.compile(r"CHAR|TEXT|STRING|CLOB|ENUM|UUID|CITEXT|OBJECT", re.I)
_NUMERIC = re.compile(r"INT|DECIMAL|NUMERIC|NUMBER|FLOAT|DOUBLE|REAL|MONEY|CURRENCY", re.I)
_DATE = re.compile(r"DATE|TIME|TIMESTAMP|YEAR", re.I)
_AGGREGATE = re.compile(r"\b(total|sum|average|avg|mean|minimum|maximum|min|max|count|difference|compare|comparison|profit|revenue|sales|growth|percentage|percent|top|bottom|highest|lowest|rank|ranking)\b", re.I)
_GROUP = re.compile(r"\b(by|per|each|group|grouped|across|between|compare|comparison|difference)\b", re.I)
_TREND = re.compile(r"\b(trend|monthly|yearly|weekly|daily|over time|year over year|month over month|growth|historical)\b", re.I)
_DATA_INTENT = re.compile(r"\b(show|find|list|give|calculate|compute|compare|difference|sum|average|count|total|top|bottom|highest|lowest|rank|trend|filter|group|how many|how much|what is|which)\b", re.I)


def _words(value: Any) -> list[str]:
    # Tokenize live identifiers without changing the physical SQL names.
    # Works for underscores, spaces, PascalCase, camelCase and acronyms.
    raw = str(value)
    raw = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", raw)
    raw = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw)
    return re.findall(r"[a-z]+|\d+", raw.casefold())


def _stem(word: str) -> str:
    # Only conservative morphological normalization; never map business concepts.
    if len(word) > 5 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("es") and word[-3] in "sxz":
        return word[:-2]
    if len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _tokens(value: Any) -> set[str]:
    return {_stem(word) for word in _words(value) if word not in _COMMON and len(word) > 1}


def _column_type(info: Any) -> str:
    return str(info.get("type", "") if isinstance(info, dict) else info).upper()


def _column_description(info: Any) -> str:
    if not isinstance(info, dict):
        return ""
    return " ".join(str(info.get(key) or "") for key in ("description", "comment"))


def _metadata_score(question: str, name: str, columns: dict, extra: str = "") -> tuple[float, dict]:
    q = _tokens(question)
    name_tokens = _tokens(name)
    extra_tokens = _tokens(extra)
    col_tokens = set()
    description_tokens = set()
    numeric = text = date = 0
    matched_columns = []
    for col, info in columns.items():
        ct = _tokens(col)
        overlap = q & ct
        if overlap:
            matched_columns.append(str(col))
        col_tokens.update(ct)
        description_tokens.update(_tokens(_column_description(info)))
        typ = _column_type(info)
        numeric += bool(_NUMERIC.search(typ))
        text += bool(_TEXT.search(typ))
        date += bool(_DATE.search(typ))

    # Scores from exact lexical overlap dominate structural heuristics.
    table_hits = len(q & name_tokens)
    col_hits = len(q & col_tokens)
    desc_hits = len(q & description_tokens)
    extra_hits = len(q & extra_tokens)
    score = 11 * table_hits + 9 * col_hits + 3 * desc_hits + 2 * extra_hits
    if _AGGREGATE.search(question) and numeric:
        score += 3
    if _GROUP.search(question) and text and numeric:
        score += 2
    if _TREND.search(question) and date and numeric:
        score += 3
    return float(score), {
        "table_terms": table_hits, "column_terms": col_hits,
        "description_terms": desc_hits, "source_terms": extra_hits,
        "matched_columns": matched_columns,
        "numeric_columns": numeric, "text_columns": text, "date_columns": date,
    }


def _relationship_score(question: str, database_schema: dict, table_name: str) -> float:
    """Reward verified FK neighbors that cover additional question terms."""
    tables = database_schema.get("tables") or {}
    relationships = database_schema.get("relationships") or []
    current = tables.get(table_name) or {}
    known = _tokens(table_name)
    for column in (current.get("columns") or {}):
        known.update(_tokens(column))
    missing = _tokens(question) - known
    if not missing:
        return 0.0
    neighbors = set()
    for relation in relationships:
        if not isinstance(relation, dict):
            continue
        left, right = relation.get("from_table"), relation.get("to_table")
        if left == table_name and right in tables:
            neighbors.add(right)
        if right == table_name and left in tables:
            neighbors.add(left)
    best = 0
    for neighbor in neighbors:
        tokens = _tokens(neighbor)
        for column in (tables[neighbor].get("columns") or {}):
            tokens.update(_tokens(column))
        best = max(best, len(missing & tokens))
    return float(min(best, 3) * 4)


def _exact_hits(connector: Any, table: str, columns: dict, entities: tuple[str, ...],
                budget: list[int]) -> tuple[int, int, int]:
    """Return (max_same_column, max_same_table, errors) using verified values.

    Never concatenate SQL or run a probe without connector's safe method.
    """
    if not entities or connector is None or not callable(getattr(connector, "probe_text_values", None)):
        return 0, 0, 0
    expected = {str(x).casefold().strip() for x in entities}
    combined: set[str] = set()
    same_column = errors = 0
    for column, info in columns.items():
        if budget[0] <= 0:
            break
        typ = _column_type(info)
        if typ and not _TEXT.search(typ):
            continue
        budget[0] -= 1
        try:
            result = connector.probe_text_values(table, str(column), list(entities),
                                                 limit=max(8, len(entities)))
            matched = {str(value).casefold().strip() for value in (result or [])} & expected
            same_column = max(same_column, len(matched))
            combined.update(matched)
        except Exception as exc:
            errors += 1
            LOG.debug("table_value_probe_failed table=%r column=%r error=%s", table, column, type(exc).__name__)
    return same_column, len(combined), errors


@dataclass(frozen=True)
class RankedTable:
    source: str
    database_id: str | None
    name: str
    score: float
    evidence: dict


def rank_sources(question: str, schema: dict, sql_connectors: dict | None = None,
                 excel_sources: dict | None = None, *, max_probes: int = 120) -> list[RankedTable]:
    """Return ALL ranked tables/sheets, highest first, independent of insertion order.

    A verified exact comparison-value match strongly outranks word overlap.
    Excel row probing is deliberately not performed here to avoid scanning a
    potentially huge DataFrame for every question; Excel gets metadata scores.
    """
    sql_connectors = sql_connectors or {}
    entities = extract_entities(question)
    budget = [max(0, int(max_probes))]
    ranked = []
    databases = ((schema.get("sql") or {}).get("databases") or {})
    for db_id, db in databases.items():
        connector = sql_connectors.get(db_id)
        extra = " ".join(str(db.get(k) or "") for k in ("label", "database_name"))
        for table_name, table in (db.get("tables") or {}).items():
            columns = table.get("columns") or {}
            base, evidence = _metadata_score(question, str(table_name), columns, extra)
            related = _relationship_score(question, db, str(table_name))
            base += related
            evidence["verified_fk_neighbor_score"] = related
            same_column, same_table, errors = _exact_hits(
                connector, str(table_name), columns, entities, budget)
            # For comparisons, a complete same-column match is stronger than
            # partial matches spread across unrelated columns or tables.
            entity_count = len({str(e).casefold() for e in entities})
            if entity_count and same_column == entity_count:
                base += 100 + 15 * entity_count
            elif same_column:
                base += 15 * same_column
            elif same_table:
                base += 5 * same_table
            evidence.update({"exact_same_column": same_column,
                             "exact_same_table": same_table, "entities": entity_count,
                             "probe_errors": errors})
            ranked.append(RankedTable("sql", str(db_id), str(table_name), base, evidence))
    for sheet_name, sheet in (schema.get("excel") or {}).items():
        columns = sheet.get("columns") or {}
        if isinstance(columns, list):
            columns = {str(col): {} for col in columns}
        base, evidence = _metadata_score(question, str(sheet_name), columns)
        ranked.append(RankedTable("excel", None, str(sheet_name), base, evidence))
    return sorted(ranked, key=lambda x: (-x.score, x.source, x.database_id or "", x.name))


@dataclass(frozen=True)
class RankedGroup:
    """A connected set of SQL tables or one independent Excel sheet."""
    source: str
    database_id: str | None
    tables: tuple[str, ...]
    score: float
    relationships: tuple[dict, ...]
    evidence: dict


def _verified_relationships(db: dict) -> list[dict]:
    """Accept only catalog-backed FKs with matching, existing endpoint columns."""
    tables = db.get("tables") or {}
    valid = []
    for raw in db.get("relationships") or []:
        if not isinstance(raw, dict):
            continue
        left, right = raw.get("from_table"), raw.get("to_table")
        left_cols = raw.get("from_columns") or []
        right_cols = raw.get("to_columns") or []
        if (left not in tables or right not in tables or left == right
                or not isinstance(left_cols, list) or not isinstance(right_cols, list)
                or not left_cols or len(left_cols) != len(right_cols)):
            continue
        if not all(c in (tables[left].get("columns") or {}) for c in left_cols):
            continue
        if not all(c in (tables[right].get("columns") or {}) for c in right_cols):
            continue
        valid.append({"from_table": left, "from_columns": list(left_cols),
                      "to_table": right, "to_columns": list(right_cols)})
    return valid


def _question_metadata_tokens(question: str, table_name: str, table: dict) -> set[str]:
    """Only use metadata terms that are literally present in the question."""
    terms = _tokens(table_name)
    for column, info in (table.get("columns") or {}).items():
        terms.update(_tokens(column))
        terms.update(_tokens(_column_description(info)))
    return terms & _tokens(question)


def rank_table_groups(
    question: str,
    schema: dict,
    sql_connectors: dict | None = None,
    excel_sources: dict | None = None,
    *,
    max_tables_per_group: int = 5,
    max_groups_per_database: int = 2000,
    max_probes: int = 180,
    forced_database_id: str | None = None,
    required_table: str | None = None,
) -> list[RankedGroup]:
    """Rank single tables and minimal FK-connected groups across live databases.

    Only inspected foreign keys are edges. A bridge table can be included to
    connect two useful tables, but an extra table is penalized unless it adds
    question coverage. Groups never span separate SQL connections. This is a
    source recommendation, not a claim that a JOIN is semantically valid.
    """
    max_tables_per_group = max(1, min(int(max_tables_per_group), 8))
    max_groups_per_database = max(1, min(int(max_groups_per_database), 10000))
    singles = rank_sources(question, schema, sql_connectors, excel_sources,
                           max_probes=max_probes)
    databases = ((schema.get("sql") or {}).get("databases") or {})
    result: list[RankedGroup] = []
    for db_id, db in databases.items():
        if forced_database_id is not None and str(db_id) != str(forced_database_id):
            continue
        tables = db.get("tables") or {}
        if not tables:
            continue
        single_map = {r.name: r for r in singles
                      if r.source == "sql" and r.database_id == str(db_id)}
        if not single_map:
            continue
        rels = _verified_relationships(db)
        graph: dict[str, set[str]] = {name: set() for name in tables}
        for edge in rels:
            a, b = edge["from_table"], edge["to_table"]
            graph[a].add(b)
            graph[b].add(a)
        matched = {name: _question_metadata_tokens(question, name, data)
                   for name, data in tables.items()}

        # Grow connected sets in bounded breadth-first layers. No cartesian
        # combinations, no unverified key-name or type-based inferred joins.
        seeds = sorted(tables, key=lambda n: (-single_map[n].score, str(n)))
        queue = [frozenset((name,)) for name in seeds]
        visited = set(queue)
        cursor = 0
        while cursor < len(queue) and cursor < max_groups_per_database:
            members = queue[cursor]
            cursor += 1
            if required_table is None or required_table in members:
                ordered = tuple(sorted(members))
                union = set().union(*(matched[t] for t in members))
                # The strongest table remains the anchor; other tables must
                # add DISTINCT question-relevant fields to justify a JOIN.
                anchor = max(members, key=lambda t: (single_map[t].score, t))
                base = single_map[anchor].score
                score = (base + 15.0 * len(union - matched[anchor])
                         - 6.0 * (len(members) - 1))
                # A verified path must exist for all members. The spanning
                # edges below are also the exact relationship hints to the LLM.
                path_edges: list[dict] = []
                connected = {ordered[0]}
                while len(connected) < len(members):
                    edge = next((r for r in rels
                                 if (r["from_table"] in connected and r["to_table"] in members - connected)
                                 or (r["to_table"] in connected and r["from_table"] in members - connected)), None)
                    if edge is None:
                        break
                    path_edges.append(edge)
                    connected.add(edge["to_table"] if edge["from_table"] in connected else edge["from_table"])
                if len(connected) == len(members):
                    result.append(RankedGroup(
                        "sql", str(db_id), ordered, score, tuple(path_edges),
                        {"matched_question_terms": sorted(union),
                         "anchor_table": anchor,
                         "verified_join_edges": len(path_edges),
                         "exact_value_evidence": max(
                             single_map[t].evidence.get("exact_same_column", 0) for t in members),
                         "member_scores": {t: single_map[t].score for t in ordered}},
                    ))
            if len(members) >= max_tables_per_group:
                continue
            neighbors = set().union(*(graph[t] for t in members)) - members
            for neighbor in sorted(neighbors):
                expanded = members | {neighbor}
                if expanded not in visited:
                    visited.add(expanded)
                    queue.append(expanded)

    if forced_database_id is None and required_table is None:
        for r in singles:
            if r.source == "excel":
                result.append(RankedGroup("excel", None, (r.name,), r.score, (), r.evidence))

    # Ties favor fewer tables, then stable IDs independent of connection order.
    return sorted(result, key=lambda r: (-r.score, len(r.tables), r.source,
                                         r.database_id or "", r.tables))


def select_best_source(question: str, schema: dict, sql_connectors: dict | None = None,
                       excel_sources: dict | None = None, *,
                       forced_database_id: str | None = None,
                       required_table: str | None = None) -> dict | None:
    """Select the best FK-connected table set, not just one physical table.

    Explicit source selection can restrict the database and/or require a table.
    If all evidence is zero, do not fabricate a source selection.
    """
    if not isinstance(question, str) or not _DATA_INTENT.search(question):
        return None
    ranked = rank_table_groups(
        question, schema, sql_connectors, excel_sources,
        forced_database_id=forced_database_id, required_table=required_table,
    )
    if not ranked or ranked[0].score <= 0:
        LOG.info("table_group_ranking_no_evidence")
        return None
    # A name score cannot compensate for a missing requested field or grain.
    # Inspect complete connected groups before committing to a database scope.
    requirements = _coverage_requirements(question, schema)
    coverage = {id(group): _group_coverage(group, schema, requirements) for group in ranked}
    ranked.sort(key=lambda group: (-coverage[id(group)][0], -group.score, len(group.tables),
                                  group.source, group.database_id or "", group.tables))
    best = ranked[0]
    covered, missing = coverage[id(best)]
    tied_groups = [group for group in ranked if coverage[id(group)][0] == covered and group.score == best.score]
    tied = len(tied_groups) > 1
    replicas = tied and _same_population(tied_groups, sql_connectors or {}, excel_sources or {}, schema)
    if replicas:
        tied = False  # Stable order is safe only for proved physical duplicates.
    LOG.info("table_group_ranking_selected source=%s db=%s tables=%s score=%.1f tied=%s top=%s",
             best.source, best.database_id, best.tables, best.score, tied,
             [(x.database_id, x.tables, x.score) for x in ranked[:5]])
    # A selected group is a preferred plan, not a restriction: the planner can
    # still use any other verified table in the same database if needed.
    primary = best.evidence.get("anchor_table") if best.source == "sql" else best.tables[0]
    return {
        "source": best.source,
        "database_id": best.database_id,
        "name": primary,
        "selected_tables": list(best.tables),
        "candidate_tables": [primary] + [t for t in best.tables if t != primary],
        "verified_join_paths": [dict(edge) for edge in best.relationships],
        "score": best.score,
        "tied": tied,
        "coverage_complete": not missing,
        "missing_requirements": missing,
        "equivalent_replicas": bool(replicas),
        "semantic_resolution_possible": not _indistinguishable(tied_groups, schema),
        "alternatives": [{"source": group.source, "database_id": group.database_id,
                          "tables": list(group.tables)} for group in tied_groups],
        "evidence": best.evidence,
        "reason": "Best connected table group using inspected metadata and verified foreign keys",
    }


def _coverage_requirements(question, schema):
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.relative_means import group_reference_requests, group_reference_bindings
    from agent.reasoning.quantitative_semantics import quantitative_context
    tokens = tuple(_stem(token) for token in _words(question))
    requirements = {}
    spans = []
    for source, metadata in source_catalog(schema):
        for name in metadata.get("columns", {}):
            alias = tuple(_stem(token) for token in _words(name))
            if not alias: continue
            for index in range(len(tokens) - len(alias) + 1):
                if tokens[index:index + len(alias)] == alias:
                    spans.append((index, index + len(alias), alias, source, name))
    fields = {}
    for start, end, alias, source, name in spans:
        if any(a <= start and end <= b and b - a > end - start for a, b, *_ in spans): continue
        fields.setdefault("field:" + " ".join(alias), set()).add((source.kind, source.source_id, source.table, name))
    requirements.update({label: [frozenset((origin,)) for origin in origins] for label, origins in fields.items()})
    from agent.reasoning.question_operations import selection_facts
    from agent.reasoning.deterministic_planner import source_aliases, verified_keys
    for fact in selection_facts(question, schema):
        if not fact.ranking: continue
        subject = tuple(_stem(token) for token in _words(fact.dimension_text))
        entities = [(source, metadata) for source, metadata in source_catalog(schema)
            if subject in {tuple(_stem(token) for token in alias) for alias in source_aliases(source, metadata)}]
        if entities:
            requirements["entity:" + " ".join(subject)] = [frozenset((source.kind, source.source_id, source.table, name) for name in key)
                for source, metadata in entities for key in verified_keys(metadata)]
    for request in group_reference_requests(question):
        bindings = group_reference_bindings(schema, request.group)
        requirements["reference:" + request.group] = [frozenset(
            (source.kind, source.source_id, source.table, key) for key in keys) for source, keys in bindings]
    from agent.verification.question_constraints import aggregate_definition_bindings
    from agent.verification.constraint_registry import AggregateBinding
    for binding, _ in aggregate_definition_bindings(question, schema):
        if isinstance(binding, AggregateBinding):
            source = binding.source
            requirements["metric:" + binding.definition] = [frozenset(((source.kind, source.source_id, source.table, binding.column),))]
    context = quantitative_context(question, schema)
    if any(fact["kind"] != "clock_time" and (fact["start"] is not None or fact["end"] is not None) for fact in context["temporal"]):
        from agent.verification.plan_verifier import type_family
        requirements["temporal field"] = [frozenset(((source.kind, source.source_id, source.table, name),))
            for source, metadata in source_catalog(schema) for name, info in metadata.get("columns", {}).items()
            if type_family(info.get("type") if isinstance(info, dict) else info) in {"date", "datetime"}]
    if any(fact["kind"] == "clock_time" for fact in context["temporal"]):
        from agent.verification.plan_verifier import type_family
        requirements["clock field"] = [frozenset(((source.kind, source.source_id, source.table, name),))
            for source, metadata in source_catalog(schema) for name, info in metadata.get("columns", {}).items()
            if type_family(info.get("type") if isinstance(info, dict) else info) in {"time", "datetime"}]
    return requirements


def _group_coverage(group, schema, requirements):
    tables = (schema.get("sql", {}).get("databases", {}).get(group.database_id, {}).get("tables", {})
              if group.source == "sql" else schema.get("excel", {}))
    available = {(group.source, group.database_id if group.source == "sql" else name, name, column)
                 for name in group.tables for column in tables[name].get("columns", {})}
    missing = [label for label, alternatives in requirements.items() if not any(key <= available for key in alternatives)]
    return len(requirements) - len(missing), missing


def _same_population(groups, connectors, sheets, schema):
    """Identical schemas alone never prove that two sources contain the same data."""
    from agent.runtime.reasoning_cache import fingerprint
    identities = []
    for group in groups:
        if group.source == "excel":
            frame = sheets.get(group.tables[0])
            if frame is None: return False
            identities.append(("excel", id(frame)))
        else:
            connector = connectors.get(group.database_id)
            if connector is None: return False
            # Include the access identity: row policies may differ by login.
            properties = [getattr(connector, name, None) for name in
                          ("dialect", "host", "port", "database_name", "username")]
            if any(value is None for value in properties) or not properties[3]: return False
            tables = schema["sql"]["databases"][group.database_id]["tables"]
            identities.append(("sql", fingerprint(properties), group.tables,
                               fingerprint({name: tables[name] for name in group.tables})))
    return bool(identities) and all(identity == identities[0] for identity in identities)


def _indistinguishable(groups, schema):
    from agent.runtime.reasoning_cache import fingerprint
    evidence = []
    for group in groups:
        tables = (schema.get("sql", {}).get("databases", {}).get(group.database_id, {}).get("tables", {})
                  if group.source == "sql" else schema.get("excel", {}))
        evidence.append(fingerprint({name: tables[name] for name in group.tables}))
    return len(evidence) > 1 and len(set(evidence)) == 1
