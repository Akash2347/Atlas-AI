"""Dynamic, dataset-independent, permission-preserving query-specific schema selector.

Sits strictly AFTER RBAC/ABAC permission projection and BEFORE SQL generation:
  1. Never mutates shared immutable schema snapshots.
  2. Never recovers or exposes unauthorized tables, columns, or relationships.
  3. Preserves multi-hop verified relationship paths and intermediate bridge tables.
  4. Supports SQL databases (PostgreSQL, MSSQL, MySQL, SQLite) and Excel/CSV files.
  5. Provides bounded expansion stages (filtered -> expanded -> full authorized fallback)
     and strips internal/duplicate metadata from the SQL-generation prompt payload.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field
import hashlib
import json
import re
import threading
import time
from typing import Any

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")

_STOPWORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "by", "with", "from",
    "at", "as", "is", "are", "was", "were", "be", "been", "being", "it", "its", "this",
    "that", "these", "those", "show", "give", "get", "list", "find", "tell", "me", "us",
    "what", "which", "who", "how", "many", "much", "all", "any", "each", "every", "per",
    "can", "you", "please", "now", "only", "just", "into", "over", "than", "then", "also",
    "have", "has", "had", "do", "does", "did", "will", "would", "should", "could", "my",
    "our", "their", "them", "they", "we", "i", "about", "across", "between", "within",
    "where", "when", "data", "table", "tables", "column", "columns", "row", "rows", "record",
    "records", "value", "values", "query", "sql", "report", "chart", "graph", "dashboard",
})

_TEMPORAL_CUES: frozenset[str] = frozenset({
    "date", "day", "week", "month", "monthly", "quarter", "quarterly", "year", "yearly",
    "annual", "time", "trend", "trends", "over", "daily", "weekly", "period", "yoy", "mom",
    "qoq", "ytd", "mtd", "last", "previous", "prior", "recent", "since", "before", "after",
    "between", "history", "historical", "timeline", "series", "season", "seasonal",
})

_METRIC_CUES: frozenset[str] = frozenset({
    "total", "sum", "count", "avg", "average", "mean", "min", "max", "top", "bottom",
    "highest", "lowest", "rank", "ranking", "compare", "comparison", "growth", "change",
    "ratio", "rate", "percent", "percentage", "share", "distribution", "breakdown",
    "amount", "cost", "price", "revenue", "sales", "profit", "margin", "quantity", "qty",
    "volume", "budget", "spend", "score", "balance", "metric", "metrics",
})

_BROAD_AMBIGUOUS_PHRASES = re.compile(
    r"\b(everything|entire database|all tables|whole database|full overview|summarize the database|what is in this database)\b",
    re.I,
)

_NUMERIC_TYPE_RE = re.compile(
    r"\b(int|integer|bigint|smallint|tinyint|decimal|numeric|float|double|real|money|number|currency|percent)\b",
    re.I,
)
_TEMPORAL_TYPE_RE = re.compile(r"\b(date|time|timestamp|datetime|year|interval)\b", re.I)
_TEXT_TYPE_RE = re.compile(r"\b(char|varchar|nvarchar|text|string|clob|enum|citext|object)\b", re.I)
_ID_COL_RE = re.compile(r"(?:^id$|_id$|^pk_|_key$|uuid|guid)", re.I)
_LABEL_COL_RE = re.compile(r"(?:name|title|label|code|type|category|status|region|country|city|dept|department|group|segment|tier)", re.I)

_INTERNAL_SOURCE_KEYS: frozenset[str] = frozenset({
    "host",
    "port",
    "parameter_style",
    "server_version",
    "semantic_hints",
    "_snapshot_id",
    "_snapshot_version",
    "_instance_id",
    "_instance_version",
    "_org_id",
    "_canonical_db_id",
})

_INTERNAL_META_KEYS: frozenset[str] = frozenset({
    "description_provenance",
    "description_status",
    "_restrictions",
})

# Stage constants
MODE_FILTERED = "QUERY_SCHEMA_FILTERED"
MODE_EXPANDED = "QUERY_SCHEMA_EXPANDED"
MODE_FULL_FALLBACK = "QUERY_SCHEMA_FULL_FALLBACK"


def _stem(token: str) -> str:
    t = token.lower()
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 4 and t.endswith("ing"):
        return t[:-3]
    if len(t) > 3 and t.endswith("es") and not t.endswith(("ses", "xes", "zes")):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def tokenize_text(text: str | None) -> set[str]:
    """Split camelCase, snake_case, and prose into normalized stemmed tokens."""
    if not text:
        return set()
    spaced = _CAMEL_RE.sub(" ", str(text))
    tokens: set[str] = set()
    for raw in _TOKEN_RE.findall(spaced):
        low = raw.lower()
        if len(low) <= 1 or low in _STOPWORDS:
            continue
        tokens.add(low)
        stemmed = _stem(low)
        if len(stemmed) > 1 and stemmed not in _STOPWORDS:
            tokens.add(stemmed)
    return tokens


def estimate_tokens(serialized_text: str) -> int:
    """Fast, deterministic token estimate (~4 chars/token for compact JSON)."""
    if not serialized_text:
        return 0
    return max(1, (len(serialized_text) + 3) // 4)


@dataclass(frozen=True)
class SchemaSelectionResult:
    schema: dict[str, Any]
    mode: str  # QUERY_SCHEMA_FILTERED | QUERY_SCHEMA_EXPANDED | QUERY_SCHEMA_FULL_FALLBACK
    expansion_stage: int
    expansion_reason: str
    confidence: float
    original_table_count: int
    selected_table_count: int
    original_column_count: int
    selected_column_count: int
    relationship_paths_expanded: int
    bridge_tables_added: list[str] = field(default_factory=list)
    selected_tables: list[str] = field(default_factory=list)
    selection_ms: float = 0.0
    datasource_type: str = "sql"

    def to_log_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "expansion_stage": self.expansion_stage,
            "expansion_reason": self.expansion_reason,
            "confidence": self.confidence,
            "original_table_count": self.original_table_count,
            "selected_table_count": self.selected_table_count,
            "original_column_count": self.original_column_count,
            "selected_column_count": self.selected_column_count,
            "relationship_paths_expanded": self.relationship_paths_expanded,
            "bridge_tables_added": list(self.bridge_tables_added),
            "selected_tables": list(self.selected_tables),
            "selection_ms": round(self.selection_ms, 3),
            "datasource_type": self.datasource_type,
        }


@dataclass
class _IndexedDatabase:
    cache_key: str
    table_names: list[str]
    table_tokens: dict[str, set[str]]
    table_desc_tokens: dict[str, set[str]]
    col_tokens: dict[str, dict[str, set[str]]]
    col_desc_tokens: dict[str, dict[str, set[str]]]
    col_types: dict[str, dict[str, str]]
    pk_cols: dict[str, set[str]]
    unique_cols: dict[str, set[str]]
    adj: dict[str, list[tuple[str, dict[str, Any]]]]
    verified_rels: list[dict[str, Any]]
    total_columns: int


class _SchemaIndexCache:
    """Thread-safe LRU cache keyed strictly by authorized schema structure + snapshot version.

    Because the key hashes the exact authorized table & column set, two employees with
    different RBAC/ABAC projections can never share an index entry.
    """

    def __init__(self, max_entries: int = 64):
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _IndexedDatabase] = OrderedDict()

    @staticmethod
    def compute_key(source_id: str, db_meta: dict[str, Any]) -> str:
        tables = db_meta.get("tables") or {}
        sig_parts = [
            str(source_id),
            str(db_meta.get("_snapshot_id") or ""),
            str(db_meta.get("_snapshot_version") or ""),
            str(db_meta.get("_instance_version") or ""),
        ]
        for tname in sorted(tables.keys()):
            tmeta = tables.get(tname) or {}
            cols = sorted((tmeta.get("columns") or {}).keys()) if isinstance(tmeta, dict) else []
            sig_parts.append(f"{tname}:{','.join(cols)}")
        sig_parts.append(f"rels:{len(db_meta.get('relationships') or [])}")
        return hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()

    def get_or_build(self, source_id: str, db_meta: dict[str, Any]) -> _IndexedDatabase:
        key = self.compute_key(source_id, db_meta)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self._entries.move_to_end(key)
                return hit

        indexed = self._build(key, db_meta)
        with self._lock:
            self._entries[key] = indexed
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        return indexed

    @staticmethod
    def _build(cache_key: str, db_meta: dict[str, Any]) -> _IndexedDatabase:
        tables = db_meta.get("tables") or {}
        sem_tables = ((db_meta.get("semantic_hints") or {}).get("tables") or {}) if isinstance(db_meta.get("semantic_hints"), dict) else {}
        table_names = list(tables.keys())
        canon_map: dict[str, str] = {}
        for t in table_names:
            canon_map[str(t).casefold()] = str(t)
            tmeta = tables.get(t) or {}
            if isinstance(tmeta, dict) and tmeta.get("name"):
                canon_map.setdefault(str(tmeta["name"]).casefold(), str(t))
                if tmeta.get("schema"):
                    canon_map[f"{tmeta['schema']}.{tmeta['name']}".casefold()] = str(t)

        table_tokens: dict[str, set[str]] = {}
        table_desc_tokens: dict[str, set[str]] = {}
        col_tokens: dict[str, dict[str, set[str]]] = {}
        col_desc_tokens: dict[str, dict[str, set[str]]] = {}
        col_types: dict[str, dict[str, str]] = {}
        pk_cols: dict[str, set[str]] = {}
        unique_cols: dict[str, set[str]] = {}
        total_columns = 0

        for tname in table_names:
            tmeta = tables.get(tname) or {}
            if not isinstance(tmeta, dict):
                tmeta = {}
            table_tokens[tname] = tokenize_text(tname)
            tdesc = str(tmeta.get("description") or "")
            if not tdesc and isinstance(sem_tables.get(tname), dict):
                tdesc = str(sem_tables[tname].get("description") or "")
            table_desc_tokens[tname] = tokenize_text(tdesc)

            pks = {str(c) for c in (tmeta.get("primary_key") or []) if c}
            ucols: set[str] = set()
            for uc in (tmeta.get("unique_constraints") or []):
                if isinstance(uc, (list, tuple)):
                    ucols.update(str(c) for c in uc if c)
                elif isinstance(uc, dict):
                    ucols.update(str(c) for c in (uc.get("columns") or []) if c)
                elif isinstance(uc, str):
                    ucols.add(uc)

            raw_cols = tmeta.get("columns") or {}
            c_toks: dict[str, set[str]] = {}
            c_dtoks: dict[str, set[str]] = {}
            c_types: dict[str, str] = {}
            if isinstance(raw_cols, dict):
                for cname, cmeta in raw_cols.items():
                    total_columns += 1
                    c_toks[cname] = tokenize_text(cname)
                    if isinstance(cmeta, dict):
                        c_dtoks[cname] = tokenize_text(cmeta.get("description") or "")
                        c_types[cname] = str(cmeta.get("type") or "")
                        if cmeta.get("primary_key"):
                            pks.add(str(cname))
                    else:
                        c_dtoks[cname] = set()
                        c_types[cname] = str(cmeta or "")
            col_tokens[tname] = c_toks
            col_desc_tokens[tname] = c_dtoks
            col_types[tname] = c_types
            pk_cols[tname] = pks
            unique_cols[tname] = ucols

        # Build verified relationship adjacency strictly over AUTHORIZED tables & columns
        adj: dict[str, list[tuple[str, dict[str, Any]]]] = {t: [] for t in table_names}
        verified_rels: list[dict[str, Any]] = []
        for rel in (db_meta.get("relationships") or []):
            if not isinstance(rel, dict) or rel.get("verified") is False:
                continue
            ft = canon_map.get(str(rel.get("from_table") or "").casefold())
            tt = canon_map.get(str(rel.get("to_table") or "").casefold())
            if not ft or not tt or ft == tt:
                continue
            raw_fcols = rel.get("from_columns") or ([rel["from_column"]] if rel.get("from_column") else [])
            raw_tcols = rel.get("to_columns") or ([rel["to_column"]] if rel.get("to_column") else [])
            fcols = [str(c) for c in raw_fcols if c]
            tcols = [str(c) for c in raw_tcols if c]
            if not fcols or len(fcols) != len(tcols):
                continue
            # Enforce permission boundary: every join column must exist in the authorized columns
            ft_cols_cf = {c.casefold() for c in col_tokens.get(ft, {})}
            tt_cols_cf = {c.casefold() for c in col_tokens.get(tt, {})}
            if any(fc.casefold() not in ft_cols_cf for fc in fcols):
                continue
            if any(tc.casefold() not in tt_cols_cf for tc in tcols):
                continue
            norm_rel = {
                "from_table": ft,
                "from_columns": fcols,
                "to_table": tt,
                "to_columns": tcols,
            }
            if rel.get("cardinality"):
                norm_rel["cardinality"] = rel["cardinality"]
            verified_rels.append(norm_rel)
            adj[ft].append((tt, norm_rel))
            adj[tt].append((ft, norm_rel))

        return _IndexedDatabase(
            cache_key=cache_key,
            table_names=table_names,
            table_tokens=table_tokens,
            table_desc_tokens=table_desc_tokens,
            col_tokens=col_tokens,
            col_desc_tokens=col_desc_tokens,
            col_types=col_types,
            pk_cols=pk_cols,
            unique_cols=unique_cols,
            adj=adj,
            verified_rels=verified_rels,
            total_columns=total_columns,
        )


_INDEX_CACHE = _SchemaIndexCache(max_entries=64)


def optimize_table_payload(
    table_meta: dict[str, Any],
    selected_columns: list[str] | None = None,
    *,
    sem_table_desc: str = "",
) -> dict[str, Any]:
    """Strip internal metadata and redundant fields from a table dict for SQL generation."""
    out: dict[str, Any] = {}
    desc = str(table_meta.get("description") or sem_table_desc or "").strip()
    if desc:
        out["description"] = desc
    raw_cols = table_meta.get("columns") or {}
    allowed_set = set(selected_columns) if selected_columns is not None else None
    clean_cols: dict[str, Any] = {}
    if isinstance(raw_cols, dict):
        for cname, cmeta in raw_cols.items():
            if allowed_set is not None and cname not in allowed_set:
                continue
            if isinstance(cmeta, dict):
                c_out: dict[str, Any] = {}
                if cmeta.get("type"):
                    c_out["type"] = cmeta["type"]
                if cmeta.get("nullable") is False:
                    c_out["nullable"] = False
                if cmeta.get("primary_key"):
                    c_out["primary_key"] = True
                cdesc = str(cmeta.get("description") or "").strip()
                if cdesc:
                    c_out["description"] = cdesc
                clean_cols[cname] = c_out
            else:
                clean_cols[cname] = {"type": str(cmeta)}
    out["columns"] = clean_cols
    if table_meta.get("primary_key"):
        pks = [c for c in table_meta["primary_key"] if c in clean_cols]
        if pks:
            out["primary_key"] = pks
    if table_meta.get("unique_constraints"):
        clean_u = []
        for uc in table_meta["unique_constraints"]:
            if isinstance(uc, (list, tuple)) and all(c in clean_cols for c in uc):
                clean_u.append(list(uc))
            elif isinstance(uc, dict) and uc.get("columns") and all(c in clean_cols for c in uc["columns"]):
                clean_u.append(list(uc["columns"]))
        if clean_u:
            out["unique_constraints"] = clean_u
    return out


def optimize_sql_generation_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Strip internal/redundant metadata from a full authorized schema without dropping tables/columns."""
    if not isinstance(schema, dict):
        return {}
    out: dict[str, Any] = {}
    sql_block = schema.get("sql")
    if isinstance(sql_block, dict) and isinstance(sql_block.get("databases"), dict):
        clean_dbs: dict[str, Any] = {}
        for db_id, db_meta in sql_block["databases"].items():
            if not isinstance(db_meta, dict):
                continue
            sem_tables = ((db_meta.get("semantic_hints") or {}).get("tables") or {}) if isinstance(db_meta.get("semantic_hints"), dict) else {}
            clean_db: dict[str, Any] = {}
            for keep in ("dialect", "database_name", "label"):
                if db_meta.get(keep):
                    clean_db[keep] = db_meta[keep]
            clean_tables: dict[str, Any] = {}
            for tname, tmeta in (db_meta.get("tables") or {}).items():
                if isinstance(tmeta, dict):
                    sdesc = str((sem_tables.get(tname) or {}).get("description") or "") if isinstance(sem_tables.get(tname), dict) else ""
                    clean_tables[tname] = optimize_table_payload(tmeta, None, sem_table_desc=sdesc)
            clean_db["tables"] = clean_tables
            clean_rels = []
            for rel in (db_meta.get("relationships") or []):
                if isinstance(rel, dict) and rel.get("verified") is not False:
                    fcols = rel.get("from_columns") or ([rel["from_column"]] if rel.get("from_column") else [])
                    tcols = rel.get("to_columns") or ([rel["to_column"]] if rel.get("to_column") else [])
                    r_out = {
                        "from_table": rel.get("from_table"),
                        "from_columns": list(fcols),
                        "to_table": rel.get("to_table"),
                        "to_columns": list(tcols),
                    }
                    if rel.get("cardinality"):
                        r_out["cardinality"] = rel["cardinality"]
                    clean_rels.append(r_out)
            clean_db["relationships"] = clean_rels
            clean_dbs[db_id] = clean_db
        out["sql"] = {"databases": clean_dbs}
    else:
        out["sql"] = {"databases": {}}

    excel_block = schema.get("excel")
    if isinstance(excel_block, dict) and excel_block:
        clean_excel: dict[str, Any] = {}
        for skey, smeta in excel_block.items():
            if not isinstance(smeta, dict):
                continue
            c_sheet: dict[str, Any] = {}
            for keep in ("kind", "label", "dialect", "sheet", "source_file", "row_count", "description"):
                if smeta.get(keep) is not None and smeta.get(keep) != "":
                    c_sheet[keep] = smeta[keep]
            if isinstance(smeta.get("sheets"), dict):
                clean_sheets: dict[str, Any] = {}
                for wname, wmeta in smeta["sheets"].items():
                    if not isinstance(wmeta, dict):
                        continue
                    w_out: dict[str, Any] = {}
                    if wmeta.get("description"):
                        w_out["description"] = wmeta["description"]
                    w_cols = wmeta.get("columns") or {}
                    w_out["columns"] = {
                        cname: (
                            {k: v for k, v in cmeta.items() if k not in _INTERNAL_META_KEYS and v not in (None, "")}
                            if isinstance(cmeta, dict)
                            else {"type": str(cmeta)}
                        )
                        for cname, cmeta in (w_cols.items() if isinstance(w_cols, dict) else ())
                    }
                    clean_sheets[wname] = w_out
                c_sheet["sheets"] = clean_sheets
            else:
                raw_cols = smeta.get("columns") or {}
                clean_cols: dict[str, Any] = {}
                if isinstance(raw_cols, dict):
                    for cname, cmeta in raw_cols.items():
                        if isinstance(cmeta, dict):
                            c_out = {k: v for k, v in cmeta.items() if k not in _INTERNAL_META_KEYS and v not in (None, "")}
                            clean_cols[cname] = c_out
                        else:
                            clean_cols[cname] = {"type": str(cmeta)}
                c_sheet["columns"] = clean_cols
            clean_excel[skey] = c_sheet
        out["excel"] = clean_excel
    else:
        out["excel"] = {}
    return out


class QuerySchemaSelector:
    """Dataset-independent, graph-aware query-specific schema selector."""

    def __init__(
        self,
        *,
        max_hops: int = 4,
        small_db_table_threshold: int = 2,
        small_db_column_threshold: int = 20,
        small_table_column_threshold: int = 10,
        min_confidence: float = 0.25,
    ):
        self.max_hops = max_hops
        self.small_db_table_threshold = small_db_table_threshold
        self.small_db_column_threshold = small_db_column_threshold
        self.small_table_column_threshold = small_table_column_threshold
        self.min_confidence = min_confidence

    @staticmethod
    def _extract_followup_signals(
        conversation: list[dict[str, Any]] | None,
        knowledge_context: dict[str, Any] | None,
    ) -> tuple[set[str], set[str]]:
        """Extract query tokens and prior SQL identifiers from recent conversation & knowledge docs."""
        prior_tokens: set[str] = set()
        prior_sql_tokens: set[str] = set()
        if conversation:
            for msg in conversation[-4:]:
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") == "user":
                    prior_tokens.update(tokenize_text(msg.get("content")))
                for ctx_key in ("result", "analysis_context"):
                    ctx = msg.get(ctx_key)
                    if isinstance(ctx, dict):
                        if ctx.get("question"):
                            prior_tokens.update(tokenize_text(ctx.get("question")))
                        if ctx.get("sql"):
                            prior_sql_tokens.update(tokenize_text(ctx.get("sql")))
                        for col in (ctx.get("columns") or []):
                            prior_sql_tokens.update(tokenize_text(col))
        if isinstance(knowledge_context, dict):
            prior_tokens.update(tokenize_text(json.dumps(knowledge_context, default=str)))
        return prior_tokens, prior_sql_tokens

    def _shortest_verified_path(
        self,
        adj: dict[str, list[tuple[str, dict[str, Any]]]],
        start: str,
        goal: str,
    ) -> list[str] | None:
        if start == goal:
            return [start]
        queue: deque[list[str]] = deque([[start]])
        visited: set[str] = {start}
        while queue:
            path = queue.popleft()
            if len(path) - 1 >= self.max_hops:
                continue
            curr = path[-1]
            for nxt, _rel in adj.get(curr, ()):
                if nxt == goal:
                    return path + [nxt]
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(path + [nxt])
        return None

    def _select_sql_database(
        self,
        source_id: str,
        db_meta: dict[str, Any],
        question: str,
        *,
        q_tokens: set[str],
        prior_tokens: set[str],
        prior_sql_tokens: set[str],
        expansion_stage: int,
        expansion_reason: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        idx = _INDEX_CACHE.get_or_build(source_id, db_meta)
        orig_tables = len(idx.table_names)
        orig_cols = idx.total_columns
        sem_tables = ((db_meta.get("semantic_hints") or {}).get("tables") or {}) if isinstance(db_meta.get("semantic_hints"), dict) else {}

        # Stage 3 or tiny schema or explicitly broad/ambiguous question -> full authorized schema (still payload-optimized)
        is_broad = bool(_BROAD_AMBIGUOUS_PHRASES.search(question or ""))
        if (
            expansion_stage >= 3
            or is_broad
            or (orig_tables <= self.small_db_table_threshold and orig_cols <= self.small_db_column_threshold)
        ):
            reason = (
                expansion_reason
                if expansion_stage >= 3
                else ("broad_ambiguous_question" if is_broad else "small_schema_passthrough")
            )
            full_opt = optimize_sql_generation_schema({"sql": {"databases": {source_id: db_meta}}, "excel": {}})["sql"]["databases"][source_id]
            return full_opt, {
                "mode": MODE_FULL_FALLBACK,
                "expansion_stage": max(expansion_stage, 3) if is_broad else expansion_stage,
                "expansion_reason": reason,
                "confidence": 1.0 if not is_broad else 0.2,
                "orig_tables": orig_tables,
                "selected_tables": orig_tables,
                "orig_cols": orig_cols,
                "selected_cols": orig_cols,
                "rel_paths_expanded": 0,
                "bridge_tables": [],
                "selected_table_names": list(idx.table_names),
            }

        has_temporal_cue = bool(q_tokens & _TEMPORAL_CUES)
        has_metric_cue = bool(q_tokens & _METRIC_CUES)
        combined_tokens = q_tokens | prior_tokens

        # 1. Score every column & every table dynamically
        table_scores: dict[str, float] = {}
        col_scores: dict[str, dict[str, float]] = {}

        for tname in idx.table_names:
            t_direct = len(q_tokens & idx.table_tokens[tname])
            t_desc = len(q_tokens & idx.table_desc_tokens[tname])
            t_prior = len(prior_tokens & idx.table_tokens[tname])
            t_sql_cont = 1.0 if (idx.table_tokens[tname] and (idx.table_tokens[tname] <= prior_sql_tokens or bool(idx.table_tokens[tname] & prior_sql_tokens))) else 0.0

            c_score_map: dict[str, float] = {}
            top_col_scores: list[float] = []
            for cname, ctoks in idx.col_tokens[tname].items():
                cdtoks = idx.col_desc_tokens[tname].get(cname, set())
                ctype = idx.col_types[tname].get(cname, "")
                s = 0.0
                s += 3.0 * len(q_tokens & ctoks)
                s += 2.0 * len(q_tokens & cdtoks)
                s += 0.9 * len(prior_tokens & ctoks)
                s += 0.5 * len(prior_tokens & cdtoks)
                if ctoks & prior_sql_tokens:
                    s += 0.7
                if has_temporal_cue and _TEMPORAL_TYPE_RE.search(ctype):
                    s += 1.2
                if has_metric_cue and _NUMERIC_TYPE_RE.search(ctype) and not _ID_COL_RE.search(cname):
                    s += 0.8
                if _LABEL_COL_RE.search(cname) and _TEXT_TYPE_RE.search(ctype):
                    s += 0.35
                c_score_map[cname] = s
                if s >= 1.5:
                    top_col_scores.append(s)

            col_scores[tname] = c_score_map
            top_col_scores.sort(reverse=True)
            col_contrib = sum(top_col_scores[:3]) * 0.65
            t_score = (4.5 * t_direct) + (2.5 * t_desc) + (1.2 * t_prior) + (3.2 * t_sql_cont) + col_contrib
            table_scores[tname] = t_score

        ranked_tables = sorted(idx.table_names, key=lambda t: (-table_scores[t], t))
        max_score = table_scores[ranked_tables[0]] if ranked_tables else 0.0

        # Confidence check: if no table has meaningful lexical/semantic grounding, fall back safely
        if max_score < 2.0:
            full_opt = optimize_sql_generation_schema({"sql": {"databases": {source_id: db_meta}}, "excel": {}})["sql"]["databases"][source_id]
            return full_opt, {
                "mode": MODE_FULL_FALLBACK,
                "expansion_stage": 3,
                "expansion_reason": "low_selection_confidence",
                "confidence": round(min(1.0, max_score / 5.0), 3),
                "orig_tables": orig_tables,
                "selected_tables": orig_tables,
                "orig_cols": orig_cols,
                "selected_cols": orig_cols,
                "rel_paths_expanded": 0,
                "bridge_tables": [],
                "selected_table_names": list(idx.table_names),
            }

        # 2. Seed table selection (stage 2 expands table budget; follow-ups preserve prior SQL tables)
        max_seed_tables = 6 if expansion_stage >= 2 else (5 if prior_sql_tokens else 4)
        score_floor = max(1.5, max_score * (0.20 if expansion_stage >= 2 else 0.30))
        seed_tables = [t for t in ranked_tables if table_scores[t] >= score_floor][:max_seed_tables]
        if prior_sql_tokens:
            for t in idx.table_names:
                if t.casefold() in prior_sql_tokens and t not in seed_tables:
                    seed_tables.append(t)
        if not seed_tables:
            seed_tables = ranked_tables[:1]

        # 3. Multi-hop verified relationship graph expansion & bridge table inclusion
        selected_set: set[str] = set(seed_tables)
        bridge_tables: list[str] = []
        rel_paths_expanded = 0

        if len(seed_tables) >= 2:
            for i in range(len(seed_tables)):
                for j in range(i + 1, len(seed_tables)):
                    path = self._shortest_verified_path(idx.adj, seed_tables[i], seed_tables[j])
                    if path and len(path) > 2:
                        rel_paths_expanded += 1
                        for mid in path[1:-1]:
                            if mid not in selected_set:
                                selected_set.add(mid)
                                bridge_tables.append(mid)
                    elif path and len(path) == 2:
                        rel_paths_expanded += 1

        # In expansion stage 2, also pull in 1-hop verified neighbors with any token overlap
        if expansion_stage >= 2:
            for t in list(selected_set):
                for nxt, _rel in idx.adj.get(t, ()):
                    if nxt not in selected_set and (table_scores.get(nxt, 0.0) >= 0.8 or bool(combined_tokens & idx.table_tokens.get(nxt, set()))):
                        selected_set.add(nxt)
                        rel_paths_expanded += 1

        # 4. Collect verified relationships strictly within selected_set (and collect mandatory join keys)
        selected_rels: list[dict[str, Any]] = []
        required_join_cols: dict[str, set[str]] = {t: set() for t in selected_set}
        for rel in idx.verified_rels:
            if rel["from_table"] in selected_set and rel["to_table"] in selected_set:
                selected_rels.append(rel)
                required_join_cols[rel["from_table"]].update(rel["from_columns"])
                required_join_cols[rel["to_table"]].update(rel["to_columns"])

        # 5. Select columns per table (stage >= 1 includes all authorized columns in selected tables)
        clean_tables: dict[str, Any] = {}
        selected_col_count = 0
        ordered_selected = [t for t in idx.table_names if t in selected_set]

        for tname in ordered_selected:
            tmeta = (db_meta.get("tables") or {}).get(tname) or {}
            all_cols = list((tmeta.get("columns") or {}).keys()) if isinstance(tmeta, dict) else []
            if expansion_stage >= 1 or len(all_cols) <= self.small_table_column_threshold:
                chosen_cols = all_cols
            else:
                mandatory = set(idx.pk_cols.get(tname, set())) | set(idx.unique_cols.get(tname, set())) | required_join_cols.get(tname, set())
                c_scores = col_scores.get(tname, {})
                ranked_cols = sorted(all_cols, key=lambda c: (-c_scores.get(c, 0.0), c))
                chosen_set = set(mandatory)
                # Include all columns with direct/semantic relevance plus top analytical columns
                for c in ranked_cols:
                    if c_scores.get(c, 0.0) >= 0.7 or len(chosen_set) < min(len(all_cols), max(8, len(mandatory) + 4)):
                        chosen_set.add(c)
                chosen_cols = [c for c in all_cols if c in chosen_set]

            # Permission validation check: every chosen column MUST exist in authorized columns
            auth_cols_set = set(all_cols)
            chosen_cols = [c for c in chosen_cols if c in auth_cols_set]
            selected_col_count += len(chosen_cols)
            sdesc = str((sem_tables.get(tname) or {}).get("description") or "") if isinstance(sem_tables.get(tname), dict) else ""
            clean_tables[tname] = optimize_table_payload(tmeta, chosen_cols, sem_table_desc=sdesc)

        clean_db: dict[str, Any] = {}
        for keep in ("dialect", "database_name", "label"):
            if db_meta.get(keep):
                clean_db[keep] = db_meta[keep]
        clean_db["tables"] = clean_tables
        clean_db["relationships"] = selected_rels

        confidence = round(min(1.0, max_score / 8.0), 3)
        mode = MODE_EXPANDED if expansion_stage > 0 else MODE_FILTERED
        return clean_db, {
            "mode": mode,
            "expansion_stage": expansion_stage,
            "expansion_reason": expansion_reason or ("initial_selection" if expansion_stage == 0 else f"stage_{expansion_stage}"),
            "confidence": confidence,
            "orig_tables": orig_tables,
            "selected_tables": len(clean_tables),
            "orig_cols": orig_cols,
            "selected_cols": selected_col_count,
            "rel_paths_expanded": rel_paths_expanded,
            "bridge_tables": bridge_tables,
            "selected_table_names": ordered_selected,
        }

    def _select_excel_sources(
        self,
        excel_map: dict[str, Any],
        question: str,
        *,
        q_tokens: set[str],
        prior_tokens: set[str],
        prior_sql_tokens: set[str],
        expansion_stage: int,
        expansion_reason: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        sheet_keys = list(excel_map.keys())
        orig_sheets = 0
        orig_cols = 0
        for smeta in excel_map.values():
            if not isinstance(smeta, dict):
                continue
            if isinstance(smeta.get("sheets"), dict):
                orig_sheets += len(smeta["sheets"])
                orig_cols += sum(
                    len((wmeta.get("columns") or {}))
                    for wmeta in smeta["sheets"].values()
                    if isinstance(wmeta, dict)
                )
            else:
                orig_sheets += 1
                orig_cols += len((smeta.get("columns") or {}))

        is_broad = bool(_BROAD_AMBIGUOUS_PHRASES.search(question or ""))

        if expansion_stage >= 3 or is_broad:
            opt = optimize_sql_generation_schema({"sql": {"databases": {}}, "excel": excel_map})["excel"]
            return opt, {
                "mode": MODE_FULL_FALLBACK,
                "expansion_stage": 3,
                "expansion_reason": expansion_reason or "broad_or_full_fallback",
                "confidence": 1.0 if not is_broad else 0.2,
                "orig_tables": orig_sheets,
                "selected_tables": orig_sheets,
                "orig_cols": orig_cols,
                "selected_cols": orig_cols,
                "rel_paths_expanded": 0,
                "bridge_tables": [],
                "selected_table_names": sheet_keys,
            }

        has_temporal_cue = bool(q_tokens & _TEMPORAL_CUES)
        has_metric_cue = bool(q_tokens & _METRIC_CUES)

        def _score_columns(raw_cols: dict[str, Any]) -> tuple[dict[str, float], list[float]]:
            c_map: dict[str, float] = {}
            top_c: list[float] = []
            if isinstance(raw_cols, dict):
                for cname, cmeta in raw_cols.items():
                    ctoks = tokenize_text(cname)
                    cdtoks = tokenize_text(cmeta.get("description") if isinstance(cmeta, dict) else "")
                    ctype = str(cmeta.get("type") if isinstance(cmeta, dict) else cmeta or "")
                    s = 3.0 * len(q_tokens & ctoks) + 2.0 * len(q_tokens & cdtoks)
                    s += 0.9 * len(prior_tokens & ctoks) + (0.7 if (ctoks & prior_sql_tokens) else 0.0)
                    if has_temporal_cue and _TEMPORAL_TYPE_RE.search(ctype):
                        s += 1.2
                    if has_metric_cue and _NUMERIC_TYPE_RE.search(ctype) and not _ID_COL_RE.search(cname):
                        s += 0.8
                    if _LABEL_COL_RE.search(cname) and _TEXT_TYPE_RE.search(ctype):
                        s += 0.35
                    c_map[cname] = s
                    if s >= 1.5:
                        top_c.append(s)
            top_c.sort(reverse=True)
            return c_map, top_c

        def _pick_columns(raw_cols: dict[str, Any], cmap: dict[str, float]) -> dict[str, Any]:
            all_cols = list(raw_cols.keys()) if isinstance(raw_cols, dict) else []
            if expansion_stage >= 1 or len(all_cols) <= self.small_table_column_threshold:
                chosen_cols = all_cols
            else:
                ranked_c = sorted(all_cols, key=lambda c: (-cmap.get(c, 0.0), c))
                keep_set = {c for c in ranked_c if cmap.get(c, 0.0) >= 0.7}
                for c in ranked_c:
                    if len(keep_set) >= min(len(all_cols), 8):
                        break
                    keep_set.add(c)
                chosen_cols = [c for c in all_cols if c in keep_set]
            return {
                c: (
                    {k: v for k, v in raw_cols[c].items() if k not in _INTERNAL_META_KEYS and v not in (None, "")}
                    if isinstance(raw_cols[c], dict)
                    else {"type": str(raw_cols[c])}
                )
                for c in chosen_cols
                if c in raw_cols
            }

        sheet_scores: dict[str, float] = {}
        sheet_col_scores: dict[str, dict[str, float]] = {}
        nested_scores: dict[str, dict[str, float]] = {}
        nested_col_scores: dict[str, dict[str, dict[str, float]]] = {}

        for skey in sheet_keys:
            smeta = excel_map.get(skey) or {}
            if not isinstance(smeta, dict):
                continue
            stoks = tokenize_text(smeta.get("sheet") or smeta.get("label") or skey)
            sdtoks = tokenize_text(smeta.get("description") or "")
            if isinstance(smeta.get("sheets"), dict):
                w_scores: dict[str, float] = {}
                w_cscores: dict[str, dict[str, float]] = {}
                for wname, wmeta in smeta["sheets"].items():
                    if not isinstance(wmeta, dict):
                        continue
                    wtoks = tokenize_text(wname)
                    wdtoks = tokenize_text(wmeta.get("description") or "")
                    cmap, top_c = _score_columns(wmeta.get("columns") or {})
                    w_cscores[wname] = cmap
                    w_scores[wname] = (
                        4.0 * len(q_tokens & wtoks)
                        + 2.0 * len(q_tokens & wdtoks)
                        + 1.0 * len(prior_tokens & wtoks)
                        + sum(top_c[:3]) * 0.65
                    )
                nested_scores[skey] = w_scores
                nested_col_scores[skey] = w_cscores
                best_w = max(w_scores.values(), default=0.0)
                sheet_scores[skey] = max(best_w, 4.0 * len(q_tokens & stoks) + 2.0 * len(q_tokens & sdtoks))
            else:
                cmap, top_c = _score_columns(smeta.get("columns") or {})
                sheet_col_scores[skey] = cmap
                sheet_scores[skey] = (
                    4.0 * len(q_tokens & stoks)
                    + 2.0 * len(q_tokens & sdtoks)
                    + 1.0 * len(prior_tokens & stoks)
                    + sum(top_c[:3]) * 0.65
                )

        ranked = sorted(sheet_keys, key=lambda k: (-sheet_scores.get(k, 0.0), k))
        max_s = sheet_scores.get(ranked[0], 0.0) if ranked else 0.0

        if len(sheet_keys) == 1 or max_s < 1.5:
            chosen_sources = list(sheet_keys)
        else:
            floor = max(1.0, max_s * (0.2 if expansion_stage >= 2 else 0.35))
            chosen_sources = [k for k in ranked if sheet_scores.get(k, 0.0) >= floor][: (4 if expansion_stage >= 2 else 2)]
            if not chosen_sources:
                chosen_sources = ranked[:1]

        clean_excel: dict[str, Any] = {}
        selected_sheets_count = 0
        selected_cols = 0
        for skey in chosen_sources:
            smeta = excel_map.get(skey) or {}
            c_sheet: dict[str, Any] = {}
            for keep in ("kind", "label", "dialect", "sheet", "source_file", "row_count", "description"):
                if smeta.get(keep) is not None and smeta.get(keep) != "":
                    c_sheet[keep] = smeta[keep]
            if isinstance(smeta.get("sheets"), dict):
                w_scores = nested_scores.get(skey, {})
                w_ranked = sorted(smeta["sheets"].keys(), key=lambda w: (-w_scores.get(w, 0.0), w))
                w_max = w_scores.get(w_ranked[0], 0.0) if w_ranked else 0.0
                if len(w_ranked) == 1 or w_max < 1.5:
                    chosen_ws = list(w_ranked)
                else:
                    w_floor = max(1.0, w_max * (0.2 if expansion_stage >= 2 else 0.35))
                    chosen_ws = [w for w in w_ranked if w_scores.get(w, 0.0) >= w_floor][: (4 if expansion_stage >= 2 else 2)]
                    if not chosen_ws:
                        chosen_ws = w_ranked[:1]
                clean_ws: dict[str, Any] = {}
                for wname in chosen_ws:
                    wmeta = smeta["sheets"][wname]
                    w_out: dict[str, Any] = {}
                    if wmeta.get("description"):
                        w_out["description"] = wmeta["description"]
                    picked = _pick_columns(wmeta.get("columns") or {}, nested_col_scores.get(skey, {}).get(wname, {}))
                    w_out["columns"] = picked
                    selected_cols += len(picked)
                    selected_sheets_count += 1
                    clean_ws[wname] = w_out
                c_sheet["sheets"] = clean_ws
            else:
                picked = _pick_columns(smeta.get("columns") or {}, sheet_col_scores.get(skey, {}))
                c_sheet["columns"] = picked
                selected_cols += len(picked)
                selected_sheets_count += 1
            clean_excel[skey] = c_sheet

        reduced = (selected_sheets_count < orig_sheets) or (selected_cols < orig_cols)
        mode = MODE_EXPANDED if expansion_stage > 0 else (MODE_FILTERED if reduced else MODE_FULL_FALLBACK)
        return clean_excel, {
            "mode": mode,
            "expansion_stage": expansion_stage,
            "expansion_reason": expansion_reason or ("initial_selection" if reduced else "small_sheet_passthrough"),
            "confidence": round(min(1.0, max_s / 6.0), 3) if max_s > 0 else 1.0,
            "orig_tables": orig_sheets,
            "selected_tables": selected_sheets_count,
            "orig_cols": orig_cols,
            "selected_cols": selected_cols,
            "rel_paths_expanded": 0,
            "bridge_tables": [],
            "selected_table_names": chosen_sources,
        }

    def select(
        self,
        question: str,
        authorized_schema: dict[str, Any],
        *,
        conversation: list[dict[str, Any]] | None = None,
        knowledge_context: dict[str, Any] | None = None,
        expansion_stage: int = 0,
        expansion_reason: str = "",
    ) -> SchemaSelectionResult:
        """Select a permission-validated, query-specific schema slice for SQL generation."""
        t0 = time.perf_counter()
        q_tokens = tokenize_text(question)
        prior_tokens, prior_sql_tokens = self._extract_followup_signals(conversation, knowledge_context)

        sql_dbs = ((authorized_schema.get("sql") or {}).get("databases") or {}) if isinstance(authorized_schema, dict) else {}
        excel_map = (authorized_schema.get("excel") or {}) if isinstance(authorized_schema, dict) else {}

        out_dbs: dict[str, Any] = {}
        out_excel: dict[str, Any] = {}
        orig_tables = 0
        sel_tables = 0
        orig_cols = 0
        sel_cols = 0
        rel_paths = 0
        bridges: list[str] = []
        selected_names: list[str] = []
        modes: list[str] = []
        confidences: list[float] = []
        final_reason = expansion_reason or "initial_selection"
        final_stage = expansion_stage

        for db_id, db_meta in sql_dbs.items():
            if not isinstance(db_meta, dict):
                continue
            c_db, meta = self._select_sql_database(
                str(db_id),
                db_meta,
                question,
                q_tokens=q_tokens,
                prior_tokens=prior_tokens,
                prior_sql_tokens=prior_sql_tokens,
                expansion_stage=expansion_stage,
                expansion_reason=expansion_reason,
            )
            out_dbs[str(db_id)] = c_db
            orig_tables += meta["orig_tables"]
            sel_tables += meta["selected_tables"]
            orig_cols += meta["orig_cols"]
            sel_cols += meta["selected_cols"]
            rel_paths += meta["rel_paths_expanded"]
            bridges.extend(meta["bridge_tables"])
            selected_names.extend(meta["selected_table_names"])
            modes.append(meta["mode"])
            confidences.append(meta["confidence"])
            final_reason = meta["expansion_reason"]
            final_stage = meta["expansion_stage"]

        if excel_map:
            out_excel, meta = self._select_excel_sources(
                excel_map,
                question,
                q_tokens=q_tokens,
                prior_tokens=prior_tokens,
                prior_sql_tokens=prior_sql_tokens,
                expansion_stage=expansion_stage,
                expansion_reason=expansion_reason,
            )
            orig_tables += meta["orig_tables"]
            sel_tables += meta["selected_tables"]
            orig_cols += meta["orig_cols"]
            sel_cols += meta["selected_cols"]
            selected_names.extend(meta["selected_table_names"])
            modes.append(meta["mode"])
            confidences.append(meta["confidence"])
            if not sql_dbs:
                final_reason = meta["expansion_reason"]
                final_stage = meta["expansion_stage"]

        if MODE_FULL_FALLBACK in modes:
            overall_mode = MODE_FULL_FALLBACK
        elif MODE_EXPANDED in modes:
            overall_mode = MODE_EXPANDED
        else:
            overall_mode = MODE_FILTERED

        ds_type = "sql" if sql_dbs else ("file" if excel_map else "unknown")
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        return SchemaSelectionResult(
            schema={"sql": {"databases": out_dbs}, "excel": out_excel},
            mode=overall_mode,
            expansion_stage=final_stage,
            expansion_reason=final_reason,
            confidence=min(confidences) if confidences else 1.0,
            original_table_count=orig_tables,
            selected_table_count=sel_tables,
            original_column_count=orig_cols,
            selected_column_count=sel_cols,
            relationship_paths_expanded=rel_paths,
            bridge_tables_added=bridges,
            selected_tables=selected_names,
            selection_ms=elapsed_ms,
            datasource_type=ds_type,
        )
