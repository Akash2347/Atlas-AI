"""Resolve a connected SQL table or spreadsheet from a user question.

Only discovered source names are candidates. A typo-tolerant *full-name*
match beats a generic one-word overlap; ties are not guessed.
No dataset-specific table names, values, or columns are embedded here.
"""
from __future__ import annotations

from difflib import SequenceMatcher
from pathlib import Path
import re


def _tokens(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(value).casefold())


def _file_stem(value: str) -> str:
    filename = str(value).replace("\\", "/").rsplit("/", 1)[-1]
    stem = Path(filename).stem
    # Remove only an application-generated hexadecimal suffix, not user text.
    return re.sub(r"[_\-\s]+[0-9a-f]{8,}$", "", stem, flags=re.IGNORECASE)


def _aliases(source: str, name: str) -> list[list[str]]:
    if source == "sql":
        return [_tokens(name)]

    filename, sep, sheet = str(name).partition("::")
    aliases = [_tokens(_file_stem(filename))]
    if sep and sheet:
        aliases.append(_tokens(sheet))
    return [a for a in aliases if a]


def _match_score(alias: list[str], question: list[str]) -> float | None:
    """Every name token must match a distinct question token.

    Require exact matching for short tokens; longer words may have a small
    edit/transposition error. Multiword names naturally outrank one-word names.
    """
    if not alias or not question:
        return None

    available = set(range(len(question)))
    qualities: list[float] = []
    for token in sorted(alias, key=len, reverse=True):
        matches = []
        for i in available:
            word = question[i]
            quality = 1.0 if token == word else (
                SequenceMatcher(None, token, word).ratio()
                if min(len(token), len(word)) >= 5 else 0.0
            )
            if quality >= (1.0 if len(token) < 5 else 0.77):
                matches.append((quality, i))
        if not matches:
            return None
        quality, index = max(matches)
        available.remove(index)
        qualities.append(quality)

    # Require strong overall evidence, especially for fuzzy multiword matches.
    if sum(qualities) / len(qualities) < 0.81:
        return None
    return 10 * len(alias) + sum(qualities)


def resolve_source(question: str, schema: dict) -> dict | None:
    """Return a verified source reference, None, or raise on real ambiguity."""
    qtokens = _tokens(question)
    candidates: list[dict] = []
    for name in (schema.get("excel") or {}):
        candidates.append({"source": "excel", "name": str(name)})
    for db_id, db in ((schema.get("sql") or {}).get("databases") or {}).items():
        for table in (db.get("tables") or {}):
            candidates.append({"source": "sql", "name": str(table), "database_id": str(db_id)})

    ranked: list[tuple[float, dict]] = []
    for candidate in candidates:
        scores = [_match_score(alias, qtokens) for alias in _aliases(candidate["source"], candidate["name"])]
        scores = [s for s in scores if s is not None]
        if scores:
            ranked.append((max(scores), candidate))
    if not ranked:
        return None

    ranked.sort(key=lambda item: item[0], reverse=True)
    best_score, best = ranked[0]
    # Similar-quality matches across two sources are ambiguous, not a coin toss.
    tied = [candidate for score, candidate in ranked if best_score - score < 0.3]
    if len(tied) > 1:
        # The same table name can exist in several SQL connections. Defer to
        # column/description relevance instead of treating names as sufficient.
        if {item["source"] for item in tied} == {"sql"}:
            return None
        names = ", ".join(f"{item['source']}: {item['name']}" for item in tied[:5])
        raise ValueError(f"Multiple connected sources match your question ({names}). Specify the file, sheet, or table.")

    # A one-word name shared by a longer source name is not conclusive:
    # e.g. a generic SQL table name may also describe a spreadsheet.
    best_aliases = _aliases(best["source"], best["name"])
    matching_aliases = [
        (score, alias)
        for alias in best_aliases
        if (score := _match_score(alias, qtokens)) is not None
    ]
    strongest_alias = max(matching_aliases, key=lambda item: item[0])[1]
    if len(strongest_alias) == 1 and best_score < 12:
        matched = strongest_alias[0]
        for candidate in candidates:
            if candidate is best or candidate["source"] == best["source"]:
                continue
            if any(matched in alias for alias in _aliases(candidate["source"], candidate["name"])):
                raise ValueError(
                    "Both SQL and Excel sources could match the request. "
                    "Mention the database, table, file, or sheet name."
                )

    return best


# ---- Database-agnostic relevance routing (no dataset vocabulary) ----
# Explicit source-name resolution above is retained for compatibility.
# This second stage handles questions that refer to a table's *subject* or
# attributes rather than spelling the exact source name.

from collections import Counter
from math import log

# Ordinary question words, not domain/table/column vocabulary.
_QUESTION_WORDS = frozenset(
    "a an the i me my you your we us can could would should please give show list "
    "get find fetch display tell what which where when who how many much all any "
    "of in on at by to from for with and or as is are was were be been have "
    "has do does did data records rows values information details each every "
    "about database databases table tables file files sheet sheets".split()
)


def _terms(value: str) -> set[str]:
    """Normalize punctuation and common English inflections, not source names."""
    words = _tokens(value)
    result = set()
    for word in words:
        if word in _QUESTION_WORDS or len(word) < 3:
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith("es") and word[-3] in "sxz":
            word = word[:-2]
        elif len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        result.add(word)
    return result


def _description_text(value) -> str:
    """Extract only natural-language metadata; never treat hints as schema facts."""
    if isinstance(value, str):
        return value[:800]
    if isinstance(value, dict):
        return " ".join(_description_text(v) for k, v in value.items()
                        if k in {"description", "meaning", "summary", "purpose", "label"})
    return ""


def _candidate_documents(schema: dict, source_filter: str | None = None) -> list[dict]:
    """One SQL candidate per connection; one Excel candidate per sheet."""
    candidates = []
    if source_filter in (None, "sql"):
        sql = (schema.get("sql") or {})
        databases = sql.get("databases") or ({"default": sql} if sql.get("tables") is not None else {})
        for db_id, db in databases.items():
            tables = db.get("tables") or {}
            if not tables:
                continue
            table_docs = []
            semantic = ((db.get("semantic_hints") or {}).get("tables") or {})
            for table_name, table in tables.items():
                columns = table.get("columns") or {}
                hints = semantic.get(table_name) or {}
                identity = " ".join(str(v) for v in (
                    table_name, table.get("name", ""), table.get("schema", "")) if v)
                attributes = " ".join(str(name) for name in columns)
                descriptions = " ".join(filter(None, (
                    _description_text(table), _description_text(hints),
                    " ".join(_description_text(c) for c in columns.values()),
                )))
                table_docs.append((str(table_name), _terms(identity), _terms(attributes), _terms(descriptions)))
            db_labels = " ".join(str(x) for x in (
                db.get("label"), db.get("database_name"), db_id) if x)
            candidates.append({
                "source": "sql", "database_id": str(db_id), "name": str(db_id),
                "tables": table_docs, "label_terms": _terms(db_labels),
            })
    if source_filter in (None, "excel"):
        for name, sheet in (schema.get("excel") or {}).items():
            filename, _, tab = str(name).partition("::")
            columns = sheet.get("columns") or {}
            candidates.append({
                "source": "excel", "name": str(name), "database_id": None,
                "tables": [(str(name),
                            _terms(_file_stem(filename) + " " + tab),
                            _terms(" ".join(str(col) for col in columns)),
                            _terms(_description_text(sheet) + " " + " ".join(
                                _description_text(c) for c in columns.values())))],
                "label_terms": set(),
            })
    return candidates


def rank_sources(question: str, schema: dict, source_filter: str | None = None) -> list[dict]:
    """Rank only inspected metadata; never query rows or infer identifiers.

    Table names are weighted more than columns, and unverified AI descriptions
    less than either. Common terms across all sources receive lower weight.
    """
    candidates = _candidate_documents(schema, source_filter)
    query = _terms(question)
    if not candidates or not query:
        return []
    frequencies = Counter()
    for candidate in candidates:
        vocabulary = candidate["label_terms"].copy()
        for _, names, columns, hints in candidate["tables"]:
            vocabulary |= names | columns | hints
        frequencies.update(vocabulary)
    count = len(candidates)

    def weighted(tokens: set[str]) -> float:
        return sum(1.0 + log((count + 1) / (1 + frequencies[word]))
                   for word in query & tokens)

    ranked = []
    for candidate in candidates:
        table_scores = []
        for name, names, columns, hints in candidate["tables"]:
            score = 6.0 * weighted(names) + 2.0 * weighted(columns) + 0.75 * weighted(hints)
            evidence = query & (names | columns | hints)
            table_scores.append((score, name, evidence))
        table_scores.sort(key=lambda item: item[0], reverse=True)
        if not table_scores:
            continue
        best_score, best_table, evidence = table_scores[0]
        # Database label is relevant only when a real table was inspected.
        label_score = 7.0 * weighted(candidate["label_terms"])
        score = best_score + label_score
        if score <= 0:
            continue
        ranked.append({
            "source": candidate["source"], "name": candidate["name"],
            "database_id": candidate["database_id"], "candidate_tables": [
                name for table_score, name, _ in table_scores[:4] if table_score > 0
            ],
            "score": round(score, 4),
            "matched_terms": sorted(evidence | (query & candidate["label_terms"])),
            "reason": "Matches verified source metadata and/or unverified descriptions",
        })
    return sorted(ranked, key=lambda item: item["score"], reverse=True)


def infer_source(question: str, schema: dict, source_filter: str | None = None) -> dict | None:
    """Choose only when metadata supports a clear winner; otherwise return None.

    A None result means the caller may use a bounded semantic-model tie-breaker
    or ask a clarification. Never choose the first configured database.
    """
    ranked = rank_sources(question, schema, source_filter)
    if not ranked:
        return None
    first = ranked[0]
    second = ranked[1]["score"] if len(ranked) > 1 else 0.0
    if first["score"] < 2.0 or (second and first["score"] < second * 1.30):
        return None
    return first


def source_catalog(schema: dict, source_filter: str | None = None,
                   max_sources: int = 20) -> list[dict]:
    """Bounded metadata-only catalog for semantic disambiguation.

    Do not silently drop possible sources when the catalog is too large.
    """
    candidates = _candidate_documents(schema, source_filter)
    if len(candidates) > max_sources:
        return []
    return [{
        "source": candidate["source"],
        "identifier": candidate["database_id"] or candidate["name"],
        "tables": [{
            "name": name,
            "name_terms": sorted(names)[:20],
            "column_terms": sorted(columns)[:30],
            "description_terms": sorted(hints)[:30],
        } for name, names, columns, hints in candidate["tables"][:12]],
    } for candidate in candidates]
