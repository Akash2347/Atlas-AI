"""Evidence-first routing for questions about values inside multiple SQL databases.

This module does not assume any dataset, table, column, or filter value.
It uses exact, parameterized probes through the existing SQL connector and
returns a source only when the observed evidence distinguishes it.

The existing agent.value_routing is retained for non-entity questions.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

_LOG = logging.getLogger("atlas.routing")

# Grammar words, not data values or dataset-specific column names.
_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "for", "from", "to", "of",
    "by", "in", "on", "at", "with", "and", "or", "as", "than", "that", "this",
    "show", "give", "find", "get", "tell", "me", "what", "which", "how",
    "many", "much", "total", "each", "per", "all", "their", "them", "those",
    "compare", "comparison", "difference", "between", "versus", "vs",
    "across", "both", "only", "top", "bottom", "most", "least", "higher",
    "lower", "more", "less", "during", "over", "last", "next", "previous",
    "current", "year", "month", "week", "day", "quarter", "same",
})

_TEXT_TYPE = re.compile(
    r"(?:VAR)?CHAR|(?:NVAR)?CHAR|TEXT|STRING|CLOB|ENUM|UUID|CITEXT|NVARCHAR|VARCHAR",
    re.IGNORECASE,
)

# Language patterns are generic; no business values appear in these rules.
_COMPARE = re.compile(
    r"\bbetween\s+(?P<left>.+?)\s+and\s+(?P<right>.+?)(?:[?!.;]|$)",
    re.IGNORECASE,
)
_PAIR = re.compile(
    r"\b(?:compare|for|in|at|within)\s+(?P<left>.+?)\s+(?:and|versus|vs\.?)\s+"
    r"(?P<right>.+?)(?:[?!.;]|$)", re.IGNORECASE,
)
_VERSUS = re.compile(
    r"\b(?P<left>(?:[\w'\-]+\s+){0,4}[\w'\-]+)\s+(?:versus|vs\.?|v\.)\s+"
    r"(?P<right>(?:[\w'\-]+\s+){0,4}[\w'\-]+)(?:[?!.;]|$)",
    re.IGNORECASE,
)
_IN = re.compile(
    r"\b(?:in|at|within|for)\s+(?P<value>[A-Za-z][\w'\-]*(?:\s+[A-Za-z][\w'\-]*){0,4})"
    r"(?:[?!.;]|$)", re.IGNORECASE,
)
_TRAILING_TIME = re.compile(
    r"\s+(?:in|during|for|over|from|since|before|after)\s+(?:the\s+)?"
    r"(?:last\s+|this\s+|previous\s+|next\s+)?"
    r"(?:\d{4}|\d+\s+(?:days?|weeks?|months?|years?)|"
    r"(?:days?|weeks?|months?|years?|quarters?))\b.*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Hit:
    table: str
    column: str
    values: frozenset[str]


def _clean_phrase(text: str) -> str:
    value = str(text).strip().strip("'\"`[](){}.,!?;:")
    value = re.sub(r"\s+", " ", value)
    value = _TRAILING_TIME.sub("", value)
    return value.strip().strip("'\"`[](){}.,!?;:")


def _is_entity(text: str) -> bool:
    words = re.findall(r"[A-Za-z0-9]+", text.casefold())
    return bool(words and any(re.search("[a-z]", w) for w in words)
                and len(words) <= 6 and len(text) <= 100
                and not all(w in _STOPWORDS for w in words))


def extract_entities(question: str) -> tuple[str, ...]:
    """Extract likely filter-value phrases without inventing any data values.

    The comparison form is prioritized because both values must be present
    in the *same* candidate source, preferably in the same physical column.
    """
    if not isinstance(question, str):
        return ()
    for pattern in (_COMPARE, _PAIR, _VERSUS):
        match = pattern.search(question)
        if match:
            left = match.group("left")
            if pattern is _PAIR:
                # "compare revenue for X and Y" -> X, Y
                left = re.split(r"\b(?:for|in|at|within)\b", left, flags=re.IGNORECASE)[-1]
            pair = (_clean_phrase(left), _clean_phrase(match.group("right")))
            if all(_is_entity(x) for x in pair) and pair[0].casefold() != pair[1].casefold():
                return pair
    # Quoted strings are high-confidence user-supplied filter values.
    quoted = [_clean_phrase(m.group(1) or m.group(2)) for m in re.finditer(
        r"'([^']{2,100})'|\"([^\"]{2,100})\"", question)]
    quoted = list(dict.fromkeys(x for x in quoted if _is_entity(x)))
    if quoted:
        return tuple(quoted[:4])
    # Single location/entity expression; avoid extracting generic question text.
    match = _IN.search(question)
    if match:
        value = _clean_phrase(match.group("value"))
        if _is_entity(value):
            return (value,)
    return ()


def _text_columns(database_schema: dict):
    for table_name, table in (database_schema.get("tables") or {}).items():
        for column_name, info in (table.get("columns") or {}).items():
            dtype = info.get("type") if isinstance(info, dict) else info
            # Unknown types are probed only when the connector supports it;
            # known numeric/date/binary types are skipped.
            if dtype is None or not str(dtype).strip() or _TEXT_TYPE.search(str(dtype)):
                yield str(table_name), str(column_name)


def _metadata_score(question: str, db_schema: dict, matched_table: str) -> int:
    """Tie-break using real metadata, not assumptions about metric synonyms."""
    qtokens = set(re.findall(r"[a-z0-9]+", question.casefold())) - _STOPWORDS
    if not qtokens:
        return 0
    tables = db_schema.get("tables") or {}
    score = 0
    for table_name, table in tables.items():
        names = [table_name, *(table.get("columns") or {}).keys()]
        tokens = set()
        for name in names:
            tokens.update(re.findall(r"[a-z0-9]+", str(name).casefold()))
        overlap = len(qtokens & tokens)
        score = max(score, overlap + (1 if table_name == matched_table else 0))
    return score


def _rank_database(question: str, db_schema: dict, connector: Any,
                   entities: tuple[str, ...]) -> tuple[tuple[int, int, int], list[_Hit], int]:
    expected = {entity.casefold() for entity in entities}
    hits: list[_Hit] = []
    errors = 0
    for table_name, column_name in _text_columns(db_schema):
        try:
            found = connector.probe_text_values(
                table_name, column_name, list(entities), limit=max(8, len(entities))
            )
        except Exception as exc:
            errors += 1
            # Do not silently pretend an unavailable probe means no matching data.
            _LOG.debug("value_probe_failed table=%r column=%r type=%s",
                       table_name, column_name, type(exc).__name__)
            continue
        matched = frozenset(str(v).casefold().strip() for v in (found or [])) & expected
        if matched:
            hits.append(_Hit(table_name, column_name, matched))
    if not hits:
        return (0, 0, 0), [], errors
    # Strongest signal: ALL requested comparison values coexist in one column.
    max_same_column = max(len(h.values) for h in hits)
    by_table: dict[str, set[str]] = {}
    for hit in hits:
        by_table.setdefault(hit.table, set()).update(hit.values)
    max_same_table = max(map(len, by_table.values()))
    all_values = set().union(*(h.values for h in hits))
    best_table = max(by_table, key=lambda name: (len(by_table[name]),
                                                 _metadata_score(question, db_schema, name)))
    lexical = _metadata_score(question, db_schema, best_table)
    # Lexical score is a tie-breaker ONLY after exact value coverage.
    return (max_same_column, max_same_table, len(all_values)), hits, errors


def discover_value_source(question: str, schema: dict,
                          sql_connectors: dict, *, allow_legacy: bool = True) -> dict | None:
    """Choose a SQL database from exact row-value evidence, or abstain.

    Returns the same shape expected by QueryPlanner.create_plan:
    {"source": "sql", "database_id": "...", "name": "..."}.
    """
    databases = ((schema.get("sql") or {}).get("databases") or {})
    if len(databases) < 2:
        return None
    routing_question = question
    for db in databases.values():
        for table in (db.get("tables") or {}).values():
            for column in (table.get("columns") or {}):
                routing_question = re.sub(r"\s+by\s+" + re.escape(column) + r"[?.!]*$", "", routing_question, flags=re.I)
    entities = extract_entities(routing_question)
    if not entities:
        return None

    ranked = []
    total_errors = 0
    for database_id, db_schema in databases.items():
        connector = sql_connectors.get(database_id)
        if connector is None or not callable(getattr(connector, "probe_text_values", None)):
            continue
        coverage, hits, errors = _rank_database(question, db_schema, connector, entities)
        total_errors += errors
        if hits:
            # Metadata is a tie-breaker, never a substitute for verified values.
            best_table = max(hits, key=lambda hit: (len(hit.values),
                                                    _metadata_score(question, db_schema, hit.table))).table
            lexical = _metadata_score(question, db_schema, best_table)
            ranked.append((coverage, lexical, str(database_id), best_table, hits))
        _LOG.info("value_routing db=%s matched_entities=%d/%d columns_hit=%d probe_errors=%d",
                  database_id, coverage[2], len(entities), len(hits), errors)

    if not ranked:
        _LOG.info("value_routing inconclusive: no exact entity matches; errors=%d", total_errors)
        return None

    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    top = ranked[0]
    # All comparison values must be present in the same database and table;
    # stronger still is one shared column. Avoid cross-DB fabricated joins.
    required = len({e.casefold() for e in entities})
    if top[0][1] < required:
        _LOG.info("value_routing inconclusive: incomplete comparison coverage")
        return None
    # A comparison between multiple values in different columns may be valid,
    # but the source cannot be inferred safely without a proven relation.
    if required > 1 and top[0][0] < required:
        _LOG.info("value_routing inconclusive: comparison values not in one column")
        return None
    # If multiple databases contain all entities, use metadata only when its
    # overlap is clearly stronger. Never pick by connection insertion order.
    if len(ranked) > 1 and ranked[1][0] == top[0]:
        if top[1] <= ranked[1][1]:
            _LOG.info("value_routing ambiguous: multiple databases have equal evidence")
            return None
        if top[1] - ranked[1][1] < 2:
            _LOG.info("value_routing ambiguous: metadata difference too small")
            return None
    _LOG.info("value_routing selected db=%s table=%s exact_entities=%d",
              top[2], top[3], required)
    return {"source": "sql", "database_id": top[2], "name": top[3],
            "candidate_tables": list(dict.fromkeys(hit.table for hit in top[4])),
            "reason": "Verified exact user-provided values in the same live SQL column"}


def _candidates(question, schema):
    """Compatibility metadata diagnostic; no database reads or recursive routing."""
    return [{"database_id": str(dbid), "table": name, "column": column}
            for dbid, db in ((schema.get("sql") or {}).get("databases") or {}).items()
            for name, column in _text_columns(db)]
