"""Grounded, schema-independent natural-language summaries of local query results.

The fast path has no LLM call. Analytical questions with small complete results
may use the already-configured *local* schema model for more detailed prose.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import logging
import math
from numbers import Real
import re
from typing import Any, Callable

from config import ATLAS_DEFAULT_CURRENCY
from web_api.error_handling import DEFAULT_USER_ERROR, SAFE_MESSAGES, sanitize_user_message

_LOG = logging.getLogger("atlas.performance")

_MONETARY_WORD = re.compile(
    r"\b(?:revenue|revenues|profit|profits|loss|losses|cost|costs|expense|expenses|expenditure|expenditures|"
    r"spend|spending|price|prices|pricing|amount|amounts|income|earnings|turnover|budget|budgets|"
    r"salary|salaries|wage|wages|fee|fees|tax|taxes|payout|payouts|payment|payments|balance|balances|"
    r"debt|loan|loans|capital|investment|investments|dividend|dividends|valuation|worth|arpu|arr|mrr|gmv|"
    r"ebitda|cogs|capex|opex|cash|cashflow|receivables|payables|royalty|commission|bonus|stipend|premium|refund|refunds|"
    r"collection|collections|bsp|dues|outstanding|brokerage)\b",
    re.I,
)
_QUALIFIED_MONETARY_VALUE = re.compile(
    r"\b(?:sale|sales|order|orders|booking|bookings|transaction|transactions|deal|deals|contract|contracts|"
    r"project|projects|asset|assets|market|invoice|invoices|net|gross|total|estimated|average|avg|"
    r"lifetime|customer|property|inventory|fair|book|enterprise|monetary|financial)\s+values?\b",
    re.I,
)
_MONETARY_SALES = re.compile(
    r"^(?:total\s+sales?|net\s+sales?|gross\s+sales?|average\s+sales?|avg\s+sales?|sales?\s+revenue|sales?\s+amount|sales?\s+value|sales)(?:\s+(?:inr|usd|eur|gbp|jpy|aed|aud|cad|sgd|chf))?$",
    re.I,
)
_FINANCIAL = re.compile(
    r"(?:revenue|sales|profit|loss|cost|expense|expenditure|spend|spending|price|amount|income|"
    r"earnings|turnover|budget|fee|tax|discount|payout|salary|wage|payment|balance|debt|loan|capital|investment|dividend)",
    re.I,
)
_PERCENT_EXPLICIT = re.compile(
    r"\b(?:percent|percentage|percentages|pct|margin|margins|yield|share|"
    r"(?:percentage|pct|percent)\s+(?:increase|decrease|change|growth|difference|diff|gain|drop|variance)|"
    r"(?:increase|decrease|change|growth|difference|diff)\s+(?:percent|percentage|pct)|"
    r"(?:growth|conversion|completion|churn|retention|bounce|discount|tax|interest|occupancy|utilization|"
    r"win|success|error|failure|return|click\s+through|open|engagement|attrition|default|fill|hit|pass)\s+rates?|"
    r"rate\s+of\s+(?:growth|conversion|completion|churn|retention|return|discount|tax|interest))\b",
    re.I,
)
_MONETARY_MARGIN_OVERRIDE = re.compile(r"\b(?:amount|value|inr|usd|eur|gbp|rupees?|dollars?)\b", re.I)
_RATIO = re.compile(r"\b(?:ratio|ratios|multiple|multiples)\b", re.I)
_COUNT_HEAD = re.compile(
    r"\b(?:number\s+of|num\s+of|no\s+of|nbr\s+of|count\s+of|counts?\b|cnt\b|headcount|quantity|quantities|qty\b)",
    re.I,
)
_COUNT_ENTITY_NOUN = re.compile(
    r"\b(?:units?|items?|orders?|bookings?|transactions?|shipments?|deliveries|visits?|visitors?|clicks?|"
    r"impressions?|views?|downloads?|installs?|sessions?|events?|calls?|tickets?|leads?|deals?|"
    r"customers?|clients?|users?|members?|subscribers?|patients?|students?|employees?|staff|workers?|"
    r"projects?|records?|rows?|entries|files?|documents?|accounts?|branches?|stores?|warehouses?|locations?|products?)\b",
    re.I,
)
_IDENTIFIER = re.compile(
    r"(?:^|\b)(?:id|ids|uuid|guid|code|codes|phone|mobile|postal|zip|zipcode|pin|pincode|ssn|pan|gstin|cin|isbn|sku|"
    r"(?:account|invoice|order|serial|employee|customer|project|reference|registration|tracking|room|floor|batch|lot|policy|ticket|card)\s+(?:number|no|num|id|code))(?:\b|$)",
    re.I,
)
_DATE = re.compile(r"(?:^|\b)(?:date|datetime|timestamp|year|month|day|quarter|week|fiscal\s+year|calendar\s+year)(?:\b|$)", re.I)
_DURATION = re.compile(
    r"\b(?:duration|latency|tenure|age|lead\s+time|cycle\s+time|turnaround\s+time|response\s+time|wait\s+time|"
    r"days|hours|minutes|seconds|milliseconds|months\s+active|years\s+active)\b",
    re.I,
)
_SCORE_RANK = re.compile(r"\b(?:rank|ranking|score|scores|rating|ratings|nps|csat|grade|priority|index)\b", re.I)
_COORDINATE = re.compile(r"\b(?:latitude|longitude|lat|lon|lng|x\s+coord|y\s+coord|coordinates?)\b", re.I)
_MEASUREMENT = re.compile(
    r"\b(?:weight|height|length|width|depth|area|sqft|sq\s+ft|square\s+feet|sq\s+m|acres|hectares|"
    r"distance|km|kilometers|miles|meters|kg|kilograms|grams|tons|tonnes|lbs|liters|litres|gallons|"
    r"temperature|celsius|fahrenheit|voltage|wattage|kwh|speed|mph|kmh|floors|bedrooms|bathrooms|capacity)\b",
    re.I,
)
_CURRENCY_META_COL = re.compile(r"^(?:currency|currency_code|curr_code|iso_currency)$", re.I)
_COLUMN_CURRENCY = re.compile(r"(?:^|[_\s(-])(INR|USD|EUR|GBP|JPY|AED|AUD|CAD|SGD|CHF)(?:$|[_\s)-])", re.I)
_GENERIC_METRIC_COL = re.compile(r"^(?:value|result|total|amount|sum|net|metric|figure|answer)$", re.I)
_CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "AUD": "A$",
    "CAD": "C$",
    "SGD": "S$",
}


def _normalize_phrase(value: str) -> str:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value))
    return re.sub(r"\s+", " ", text.replace("_", " ").replace("-", " ").strip())


def _is_currency_meta_column(field: str) -> bool:
    return bool(_CURRENCY_META_COL.match(str(field).strip()))


def _is_unknown_currency_marker(value: object) -> bool:
    return value is None or str(value).strip().casefold() in {"", "unknown", "none", "null", "n/a", "unspecified"}


def _row_level_currency(rows: list[dict]) -> tuple[str | None, bool]:
    """Detect uniform currency code or explicit unknown currency from a currency column in rows."""
    if not rows or not all(isinstance(r, dict) for r in rows):
        return None, False
    from web_api.currency import currency_code
    for key in rows[0]:
        if not _is_currency_meta_column(key):
            continue
        raw_values = [r.get(key) for r in rows if r.get(key) is not None and str(r.get(key)).strip() != ""]
        if not raw_values:
            return None, True
        codes = {currency_code(v) for v in raw_values}
        if len(codes) == 1 and next(iter(codes)) is not None:
            return next(iter(codes)), False
        if all(_is_unknown_currency_marker(v) for v in raw_values):
            return None, True
    return None, False


def _pluralize_unit(word: str) -> str:
    w = word.strip().lower()
    if not w or w.endswith("s"):
        return w
    if w.endswith("y") and len(w) > 2 and w[-2] not in "aeiou":
        return w[:-1] + "ies"
    return w + "s"


def _extract_count_unit(col_text: str, sql_ev: dict | None = None) -> str | None:
    m = re.search(r"\b(?:number|num|no|nbr|count|quantity|qty|total)\s+of\s+([a-z][a-z\s]*)$", col_text, re.I)
    if m:
        noun = re.sub(r"^(?:total|distinct|unique|active|completed|new)\s+", "", m.group(1).strip(), flags=re.I)
        return _pluralize_unit(noun) if noun else None
    m2 = re.search(r"^([a-z][a-z\s]*?)\s+(?:count|counts|cnt|quantity|qty|volume)$", col_text, re.I)
    if m2:
        noun = re.sub(r"^(?:total|distinct|unique|average|avg)\s+", "", m2.group(1).strip(), flags=re.I)
        return _pluralize_unit(noun) if noun else None
    if re.fullmatch(r"(?:total\s+|average\s+|avg\s+)?(?:units?\s+sold|items?\s+sold|orders?|bookings?|transactions?|sales|customers?|projects?|employees?|records?|shipments?|visits?|tickets?|leads?|deals?)", col_text, re.I):
        noun = re.sub(r"^(?:total|average|avg)\s+", "", col_text.strip(), flags=re.I)
        return noun.lower()
    if sql_ev and sql_ev.get("inner_columns"):
        for _, inner_col in sql_ev["inner_columns"]:
            inner_norm = _normalize_phrase(inner_col).casefold()
            if inner_norm not in {"id", "*"} and not inner_norm.endswith(" id"):
                return _pluralize_unit(inner_norm)
    return None


def _sql_column_evidence(result: dict, columns: list[str]) -> dict[str, dict]:
    """Extract per-column AST evidence (aggregation, expressions, referenced schema types) from verified SQL."""
    sql = result.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        return {}
    try:
        import sqlglot
        from sqlglot import exp
        dialect = str(result.get("dialect") or "sqlite").lower()
        read_dialect = {"mssql": "tsql", "mysql": "mysql", "sqlite": "sqlite"}.get(dialect, dialect)
        tree = sqlglot.parse_one(sql, read=read_dialect)
    except Exception:
        return {}
    if not isinstance(tree, exp.Select):
        select_node = tree.find(exp.Select)
        if select_node is None:
            return {}
        tree = select_node
    schema_tables = ((result.get("source_schema") or result.get("schema") or {}).get("tables") or {})
    table_aliases = {t.alias_or_name: t.name for t in tree.find_all(exp.Table) if t.name}
    default_table = next(iter(table_aliases.values()), next(iter(schema_tables.keys()), None))
    evidence: dict[str, dict] = {}
    selects = list(tree.selects)
    for idx, sel in enumerate(selects):
        alias = sel.alias_or_name or sel.output_name or (columns[idx] if idx < len(columns) else f"col_{idx}")
        node = sel.this if isinstance(sel, exp.Alias) else sel
        while isinstance(node, (exp.Paren, exp.Cast, exp.TryCast)):
            node = node.this
        agg = None
        if isinstance(node, exp.Count) or (isinstance(node, exp.Anonymous) and str(node.name).upper() in {"COUNT", "COUNT_BIG"}):
            agg = "count"
        elif isinstance(node, exp.Sum):
            agg = "sum"
        elif isinstance(node, exp.Avg):
            agg = "avg"
        elif isinstance(node, exp.Min):
            agg = "min"
        elif isinstance(node, exp.Max):
            agg = "max"
        elif isinstance(node, (exp.RowNumber, exp.Rank, exp.DenseRank)):
            agg = "rank"
        elif sel.find(exp.Count) and not sel.find(exp.Div) and not sel.find(exp.Sum) and not sel.find(exp.Avg):
            agg = "count"
        div_node = node if isinstance(node, exp.Div) else node.find(exp.Div)
        is_division = div_node is not None
        multiplied_by_100 = False
        if isinstance(node, (exp.Mul, exp.Div)) or is_division:
            for lit in sel.find_all(exp.Literal):
                if str(lit.this) in {"100", "100.0", "100.00"}:
                    multiplied_by_100 = True
        num_sql = div_node.this.sql() if isinstance(div_node, exp.Div) and div_node.this else ""
        den_sql = div_node.expression.sql() if isinstance(div_node, exp.Div) and div_node.expression else ""
        inner_cols = []
        db_types = []
        schema_units = []
        is_pk = False
        for col_node in sel.find_all(exp.Column):
            c_name = col_node.name
            t_alias = col_node.table
            t_name = table_aliases.get(t_alias, t_alias or default_table)
            inner_cols.append((t_name, c_name))
            col_meta = ((schema_tables.get(t_name) or {}).get("columns") or {}).get(c_name)
            if isinstance(col_meta, dict):
                if col_meta.get("type"):
                    db_types.append(str(col_meta["type"]).upper())
                if col_meta.get("unit"):
                    schema_units.append(str(col_meta["unit"]))
                if col_meta.get("pk") or col_meta.get("primary_key"):
                    is_pk = True
        info = {
            "sql_expression": sel.sql(),
            "agg": agg,
            "is_division": is_division,
            "multiplied_by_100": multiplied_by_100,
            "numerator_sql": num_sql,
            "denominator_sql": den_sql,
            "inner_columns": inner_cols,
            "db_types": db_types,
            "schema_units": schema_units,
            "is_pk": is_pk and agg is None and len(inner_cols) == 1,
        }
        evidence[str(alias).casefold()] = info
        if idx < len(columns):
            evidence.setdefault(str(columns[idx]).casefold(), info)
    return evidence


def _has_monetary_evidence(text: str) -> bool:
    norm = _normalize_phrase(text).casefold()
    if _COUNT_HEAD.search(norm) and not re.search(r"\b(?:value|amount|revenue|price|cost|profit|loss)\b", norm):
        return False
    return bool(_MONETARY_WORD.search(norm) or _QUALIFIED_MONETARY_VALUE.search(norm) or _MONETARY_SALES.match(norm))


def _determine_monetary_role(col_text: str, question: str = "") -> str:
    combined = f"{col_text} {question}".casefold() if _GENERIC_METRIC_COL.match(col_text) else col_text
    if re.search(r"\b(?:profit|profits|earnings|ebitda|net\s+income)\b", combined):
        return "profit"
    if re.search(r"\b(?:loss|losses)\b", combined):
        return "loss"
    if re.search(r"\b(?:revenue|revenues|sales|turnover|income|gmv)\b", combined):
        return "revenue"
    if re.search(r"\b(?:cost|costs|expense|expenses|expenditure|expenditures|spend|spending|cogs|capex|opex)\b", combined):
        return "cost"
    return "monetary"


def _classify_column_semantic(
    column: str,
    sql_ev: dict,
    question: str,
    row_curr: str | None,
    result_curr: str | None,
    result_curr_unknown: bool,
) -> dict[str, str]:
    from web_api.currency import currency_code
    col_text = _normalize_phrase(column).casefold()
    agg = sql_ev.get("agg")
    inner_text = " ".join(_normalize_phrase(c).casefold() for _, c in (sql_ev.get("inner_columns") or []))
    schema_units = [u.strip() for u in (sql_ev.get("schema_units") or []) if u and str(u).strip()]
    db_types = [t.upper() for t in (sql_ev.get("db_types") or [])]

    def attach_currency(sem: dict[str, str]) -> dict[str, str]:
        col_curr_match = _COLUMN_CURRENCY.search(column)
        unit_curr = next((currency_code(u) for u in schema_units if currency_code(u)), None)
        detected_curr = (col_curr_match.group(1).upper() if col_curr_match else None) or unit_curr or row_curr or result_curr
        if detected_curr:
            sem["currency"] = detected_curr
            sem["confidence"] = "explicit"
        elif result_curr_unknown:
            sem["currency_unknown"] = True  # type: ignore[assignment]
        if agg:
            sem["aggregation"] = agg
        if sql_ev.get("sql_expression"):
            sem["sql_expression"] = sql_ev["sql_expression"]
        return sem

    def with_meta(sem: dict[str, str]) -> dict[str, str]:
        if agg:
            sem["aggregation"] = agg
        if sql_ev.get("sql_expression"):
            sem["sql_expression"] = sql_ev["sql_expression"]
        return sem

    # 1. Explicit SQL rank/row_number or count aggregation
    if agg == "rank":
        return with_meta({"type": "ranking", "role": "ranking", "confidence": "sql"})
    if agg == "count" and not sql_ev.get("is_division"):
        unit = _extract_count_unit(col_text, sql_ev)
        sem = {"type": "count", "role": "count", "confidence": "sql"}
        if unit:
            sem["unit"] = unit
        return with_meta(sem)

    # 2. Identifiers (primary keys or ID/code/number patterns, excluding 'number of X')
    if sql_ev.get("is_pk") or (not _COUNT_HEAD.search(col_text) and _IDENTIFIER.search(col_text)):
        return with_meta({"type": "identifier", "role": "identifier", "confidence": "schema" if sql_ev.get("is_pk") else "alias"})

    # 3. Dates, timestamps, and durations
    if any(t in {"DATE", "DATETIME", "DATETIME2", "SMALLDATETIME", "TIMESTAMP", "TIME"} for t in db_types) or (
        _DATE.search(col_text) and not _has_monetary_evidence(col_text) and not _COUNT_HEAD.search(col_text)
    ):
        return with_meta({"type": "date", "role": "date", "confidence": "schema" if db_types else "alias"})
    if _DURATION.search(col_text) and not _has_monetary_evidence(col_text):
        return with_meta({"type": "duration", "role": "duration", "confidence": "alias"})

    # 4. Per-unit metrics (e.g., "Revenue Per Customer", "Profit Per Unit", "Orders Per Customer")
    per_match = re.match(r"^(.+?)\s+per\s+(.+)$", col_text, re.I)
    if per_match:
        num_part, den_part = per_match.group(1).strip(), per_match.group(2).strip()
        if _has_monetary_evidence(num_part):
            return attach_currency({
                "type": "currency",
                "role": "per_unit_monetary",
                "per_unit": den_part,
                "unit": f"per {den_part}",
                "confidence": "alias",
            })
        if _COUNT_HEAD.search(num_part) or _COUNT_ENTITY_NOUN.search(num_part):
            return with_meta({
                "type": "count",
                "role": "per_unit_count",
                "per_unit": den_part,
                "unit": f"per {den_part}",
                "confidence": "alias",
            })

    if sql_ev.get("is_division") and not sql_ev.get("multiplied_by_100"):
        num_sql_norm = _normalize_phrase(sql_ev.get("numerator_sql", "")).casefold()
        den_sql_norm = _normalize_phrase(sql_ev.get("denominator_sql", "")).casefold()
        if _has_monetary_evidence(num_sql_norm) and not _has_monetary_evidence(den_sql_norm) and not _PERCENT_EXPLICIT.search(col_text) and not _RATIO.search(col_text):
            return attach_currency({"type": "currency", "role": "per_unit_monetary", "confidence": "sql"})

    # 5. Ratios and multiples (e.g., "Conversion Ratio", "Quick Ratio")
    if _RATIO.search(col_text):
        return with_meta({"type": "ratio", "role": "ratio", "confidence": "alias"})

    # 6. Percentages, margins, and rates (e.g., "Profit Margin", "Growth Rate", "Discount Percentage")
    if any(u in {"%", "percent", "percentage"} for u in (u.lower() for u in schema_units)) or sql_ev.get("multiplied_by_100"):
        return with_meta({"type": "percentage", "role": "percentage", "unit": "%", "confidence": "sql"})
    if _PERCENT_EXPLICIT.search(col_text) and not _MONETARY_MARGIN_OVERRIDE.search(col_text):
        return with_meta({"type": "percentage", "role": "percentage", "unit": "%", "confidence": "alias"})

    # 7. Counts and quantities (e.g., "Number of Sales", "Sales Count", "Number of Orders", "Units Sold", "Quantity")
    has_monetary_head = bool(
        re.search(r"\b(?:value|values|amount|amounts|revenue|revenues|price|prices|cost|costs|expense|expenses|expenditure|spend|profit|profits|loss|losses|salary|budget|income|earnings|turnover|fee|tax|payment|balance)\b", col_text)
    )
    if _COUNT_HEAD.search(col_text) and not has_monetary_head:
        unit = _extract_count_unit(col_text, sql_ev)
        sem = {"type": "count", "role": "count", "confidence": "alias"}
        if unit:
            sem["unit"] = unit
        return with_meta(sem)
    if _COUNT_ENTITY_NOUN.search(col_text) and not has_monetary_head and not _MONETARY_SALES.match(col_text):
        unit = _extract_count_unit(col_text, sql_ev)
        sem = {"type": "count", "role": "count", "confidence": "alias"}
        if unit:
            sem["unit"] = unit
        return with_meta(sem)
    if col_text in {"sales volume", "volume"} and not has_monetary_head:
        unit = "sales" if "sales" in col_text else None
        sem = {"type": "count", "role": "count", "confidence": "alias"}
        if unit:
            sem["unit"] = unit
        return with_meta(sem)
    if _MONETARY_SALES.match(col_text) and inner_text and (_COUNT_HEAD.search(inner_text) or re.search(r"\b(?:quantity|qty|units|count)\b", inner_text)):
        return with_meta({"type": "count", "role": "count", "unit": "sales", "confidence": "sql"})

    # 8. Scores, rankings, coordinates, and physical measurements
    if _SCORE_RANK.search(col_text) and not has_monetary_head:
        return with_meta({"type": "score", "role": "score", "confidence": "alias"})
    if _COORDINATE.search(col_text):
        return with_meta({"type": "coordinate", "role": "coordinate", "confidence": "alias"})
    if _MEASUREMENT.search(col_text) and not has_monetary_head:
        return with_meta({"type": "measurement", "role": "measurement", "confidence": "alias"})

    # 9. Monetary values (supported by column name, SQL operand, DB MONEY type, or question context for generic alias)
    question_is_monetary = bool(_MONETARY_WORD.search(question) or _QUALIFIED_MONETARY_VALUE.search(question)) and not bool(
        re.search(r"\b(?:how\s+many|count|number\s+of|percentage|percent|margin|ratio)\b", question, re.I)
    )
    is_db_money = any(t in {"MONEY", "SMALLMONEY", "CURRENCY"} for t in db_types) or any(currency_code(u) for u in schema_units)
    is_col_monetary = bool(
        _MONETARY_WORD.search(col_text)
        or _QUALIFIED_MONETARY_VALUE.search(col_text)
        or _MONETARY_SALES.match(col_text)
        or is_db_money
        or (agg in {"sum", "avg", "min", "max"} and inner_text and _has_monetary_evidence(inner_text))
        or (_GENERIC_METRIC_COL.match(col_text) and (_has_monetary_evidence(inner_text) or question_is_monetary))
    )
    if is_col_monetary:
        role = _determine_monetary_role(col_text, question if _GENERIC_METRIC_COL.match(col_text) else "")
        return attach_currency({"type": "currency", "role": role, "confidence": "schema" if is_db_money else "alias"})

    return with_meta({"type": "unknown", "role": "unknown", "confidence": "fallback"})


def column_semantics(result: dict, question: str = "", history: list[dict] | None = None) -> dict[str, dict[str, str]]:
    """Determine the semantic type of each result column dynamically from query, schema, question, and result evidence."""
    from web_api.currency import currency_code
    explicit = result.get("column_semantics") or result.get("semantic_columns") or {}
    rows = [row for row in (result.get("rows") or []) if isinstance(row, dict)]
    columns = [str(c) for c in (result.get("columns") or [key for row in rows for key in row])]
    unique_columns = list(dict.fromkeys(columns))
    row_curr, row_curr_unknown = _row_level_currency(rows)
    result_curr = None
    result_curr_unknown = row_curr_unknown
    for key in ("source_currency", "currency"):
        if key in result and not isinstance(result.get(key), dict):
            val = result.get(key)
            if _is_unknown_currency_marker(val):
                result_curr_unknown = True
            elif code := currency_code(val):
                result_curr = code
    prev_analysis = result.get("previous_analysis") or (result.get("analysis_context") or {}).get("previous") or {}
    prev_question = prev_analysis.get("question") or prev_analysis.get("previous_question") or ""
    if not prev_question and history:
        prev_question = next((str(m.get("content", "")) for m in reversed(history) if m.get("role") == "user" and m.get("content") != question), "")
    question_text = f"{question} {result.get('question', '')} {prev_question}".strip()
    sql_evidence = _sql_column_evidence(result, unique_columns)
    output: dict[str, dict[str, str]] = {}
    for column in unique_columns:
        supplied = explicit.get(column) if isinstance(explicit, dict) else None
        sql_ev = sql_evidence.get(column.casefold(), {})
        inferred = _classify_column_semantic(column, sql_ev, question_text, row_curr, result_curr, result_curr_unknown)
        # Never misclassify pure non-numeric text dimensions (e.g. project_name, product_type) as count/currency.
        if inferred.get("type") in {"count", "currency", "percentage", "percentage_fraction", "ratio", "score", "measurement"}:
            sample_vals = [r.get(column) for r in rows[:25] if r.get(column) is not None and str(r.get(column)).strip() != ""]
            if sample_vals and all(_to_decimal(v) is None for v in sample_vals):
                inferred = {"type": "unknown", "role": "dimension", "confidence": "fallback"}
                if sql_ev.get("sql_expression"):
                    inferred["sql_expression"] = sql_ev["sql_expression"]
        if isinstance(supplied, dict) and supplied.get("type"):
            supplied_conf = str(supplied.get("confidence", "explicit"))
            # If supplied was only an older alias inference and our dynamic classifier found a more specific non-monetary type (like count/percentage), use the dynamic classification.
            if supplied_conf == "alias" and inferred["type"] not in {"unknown", supplied["type"]}:
                output[column] = inferred
                continue
            sem: dict[str, str] = {
                **inferred,
                "type": str(supplied["type"]),
                "confidence": supplied_conf,
            }
            if sem["type"] != "currency":
                sem.pop("currency", None)
                sem.pop("currency_unknown", None)
            elif "currency" in supplied:
                raw_curr = supplied.get("currency")
                if _is_unknown_currency_marker(raw_curr):
                    sem.pop("currency", None)
                    sem["currency_unknown"] = True  # type: ignore[assignment]
                else:
                    sem["currency"] = currency_code(raw_curr) or str(raw_curr).strip().upper()
            elif supplied.get("currency_unknown"):
                sem.pop("currency", None)
                sem["currency_unknown"] = True  # type: ignore[assignment]
            elif supplied_conf == "explicit":
                # Explicit column_semantics={"col": {"type": "currency"}} without a currency key means unknown currency.
                sem.pop("currency", None)
            output[column] = sem
        else:
            output[column] = inferred
    return output


def field_semantics_summary(result: dict, question: str = "", history: list[dict] | None = None) -> list[dict]:
    """Build structured per-field semantic metadata for Qwen result interpretation."""
    semantics = column_semantics(result, question, history)
    rows = [row for row in (result.get("rows") or []) if isinstance(row, dict)]
    sample_row = rows[0] if rows else {}
    summary = []
    for column, sem in semantics.items():
        if _internal_field(column) or _is_currency_meta_column(column):
            continue
        sem_type = sem.get("type", "unknown")
        is_monetary = sem_type == "currency"
        resolved_curr = _resolve_display_currency(sem) if is_monetary else None
        raw_val = sample_row.get(column)
        entry = {
            "field": column,
            "semantic_type": sem_type,
            "role": sem.get("role", sem_type),
            "is_monetary": is_monetary,
            "currency": resolved_curr,
            "unit": sem.get("unit"),
            "per_unit": sem.get("per_unit"),
            "aggregation": sem.get("aggregation"),
            "sql_expression": sem.get("sql_expression"),
            "sample_value": raw_val,
            "formatted_value": _semantic_value(raw_val, sem) if raw_val is not None else None,
        }
        summary.append({k: v for k, v in entry.items() if v is not None or k in {"field", "semantic_type", "is_monetary"}})
    return summary


def _to_decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, (float, Real)):
        number = float(value)
        if not math.isfinite(number):
            return None
        return Decimal(str(value) if isinstance(value, float) else str(number))
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return None
        try:
            dec = Decimal(cleaned)
            return dec if dec.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _indian_commas(digits: str) -> str:
    if len(digits) <= 3:
        return digits
    last3 = digits[-3:]
    rest = digits[:-3]
    groups = []
    while rest:
        groups.append(rest[-2:])
        rest = rest[:-2]
    return ",".join(reversed(groups)) + "," + last3


def _format_decimal(dec: Decimal, max_decimals: int = 2, *, indian_grouping: bool = True,
                    keep_small_precision: bool = True) -> str:
    if not dec.is_finite():
        return str(dec)
    sign = "-" if dec < 0 else ""
    abs_dec = abs(dec)
    if abs_dec == 0:
        return "0"
    if keep_small_precision and max_decimals > 0 and Decimal(0) < abs_dec < (Decimal(10) ** -max_decimals):
        # Preserve significant digits for very small nonzero values without scientific notation.
        formatted = f"{abs_dec:.8f}".rstrip("0").rstrip(".")
        if formatted and formatted != "0":
            return f"{sign}{formatted}"
    quantum = Decimal(1) if max_decimals <= 0 else Decimal(10) ** -max_decimals
    rounded = abs_dec.quantize(quantum, rounding=ROUND_HALF_UP)
    if rounded == 0:
        return "0"
    text = f"{rounded:f}"
    int_part, _, frac_part = text.partition(".")
    grouped_int = _indian_commas(int_part) if indian_grouping else f"{int(int_part):,}"
    frac_part = frac_part.rstrip("0")
    return f"{sign}{grouped_int}.{frac_part}" if frac_part else f"{sign}{grouped_int}"


def _resolve_display_currency(semantic: dict[str, str] | None) -> str | None:
    if not semantic:
        from web_api.currency import currency_code
        return currency_code(ATLAS_DEFAULT_CURRENCY)
    if semantic.get("currency_unknown"):
        return None
    raw_curr = semantic.get("currency")
    if raw_curr is not None:
        if _is_unknown_currency_marker(raw_curr):
            return None
        from web_api.currency import currency_code
        return currency_code(raw_curr) or str(raw_curr).strip().upper()
    if semantic.get("confidence") == "explicit":
        # Explicit column semantics without a currency field denotes unknown currency provenance.
        return None
    from web_api.currency import currency_code
    return currency_code(ATLAS_DEFAULT_CURRENCY)


def _semantic_value(value, semantic: dict[str, str] | None = None, *, compact: bool = True) -> str:
    if value is None:
        return "—"
    kind = (semantic or {}).get("type", "unknown")
    if kind in {"identifier", "date"}:
        if isinstance(value, float) and math.isfinite(value) and value.is_integer():
            return str(int(value))
        return str(value)
    dec = _to_decimal(value)
    if dec is None:
        return str(value)
    if kind == "percentage_fraction":
        return _format_decimal(dec * Decimal(100), 2) + "%"
    if kind == "percentage":
        return _format_decimal(dec, 2) + "%"
    if kind == "ratio":
        return _format_decimal(dec, 2) + ":1"
    if kind == "count":
        # Counts must never be compressed into lakh/crore or given a currency symbol.
        return _format_decimal(dec, 0 if dec == dec.to_integral_value() else 2)
    if kind == "currency":
        currency = _resolve_display_currency(semantic)
        prefix = "" if not currency else _CURRENCY_SYMBOLS.get(currency, f"{currency} ")
        sign = "-" if dec < 0 else ""
        abs_dec = abs(dec)
        if abs_dec == 0:
            return f"{prefix}0"
        is_intl = bool(currency and currency.upper() != "INR")
        if is_intl:
            max_dec = 0 if (currency.upper() == "JPY" and abs_dec == abs_dec.to_integral_value()) else 2
            if compact and abs_dec >= Decimal("1000000"):
                if abs_dec >= Decimal("1000000000"):
                    scaled = _format_decimal(abs_dec / Decimal("1000000000"), 2, indian_grouping=False, keep_small_precision=False)
                    return f"{sign}{prefix}{scaled} billion"
                scaled = _format_decimal(abs_dec / Decimal("1000000"), 2, indian_grouping=False, keep_small_precision=False)
                return f"{sign}{prefix}{scaled} million"
            raw = _format_decimal(abs_dec, max_dec, indian_grouping=False)
            return f"{sign}{prefix}{raw}"
        if compact and abs_dec >= Decimal("100000"):
            lakh_rounded = (abs_dec / Decimal("100000")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if abs_dec >= Decimal("10000000") or lakh_rounded >= Decimal("100"):
                scaled = _format_decimal(abs_dec / Decimal("10000000"), 2, keep_small_precision=False)
                return f"{sign}{prefix}{scaled} crore"
            scaled = _format_decimal(abs_dec / Decimal("100000"), 2, keep_small_precision=False)
            return f"{sign}{prefix}{scaled} lakh"
        raw = _format_decimal(abs_dec, 2)
        return f"{sign}{prefix}{raw}"
    return _format_decimal(dec, 0 if dec == dec.to_integral_value() else 2)


def _human_label(value: str) -> str:
    return _normalize_phrase(value)


def _human_value(value):
    if value is None:
        return "N/A"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, (float, Decimal)):
        number = float(value)
        if not math.isfinite(number):
            return str(value)
        if number % 1 == 0:
            return f"{number:,.0f}"
        # Two decimals normally; keep more only when rounding would hide the value.
        text = f"{number:,.2f}"
        if float(text.replace(",", "")) == 0:
            text = f"{number:,.6g}"
        return text.rstrip("0").rstrip(".") if "." in text else text
    return str(value)


def _is_number(value) -> bool:
    return isinstance(value, (Real, Decimal)) and not isinstance(value, bool) and math.isfinite(float(value))


def _metric_label(field: str, question: str) -> str:
    label = _human_label(field)
    # Generic SQL aliases need the user's metric intent for a readable sentence.
    if label.casefold() in {"value", "result", "total", "amount", "sum", "net", "metric", "figure"}:
        for pattern, metric in (
            (r"\b(?:spend|spent|expenditure)\b", "total expenditure"),
            (r"\b(?:cost|costs|expense|expenses)\b", "total cost"),
            (r"\brevenue\b", "total revenue"),
            (r"\bsales\b", "total sales"),
            (r"\bprofit\b", "total profit"),
            (r"\bloss\b", "total loss"),
            (r"\brating\b", "rating"),
            (r"\borders?\b", "number of orders"),
            (r"\bcount\b", "count"),
        ):
            if re.search(pattern, question, re.I):
                return metric
    if re.search(r"\b(?:spend|spent|expenditure)\b", question, re.I) and re.search(r"\b(?:cost|expense|spend|expenditure)\b", label, re.I):
        if "expenditure" in question.casefold() or re.search(r"\b(?:spend|spent)\b", question, re.I):
            if label.casefold() in {"cost", "total cost", "expense", "total expense", "spend", "total spend", "expenditure", "total expenditure"}:
                return "total expenditure"
    return label


def _statement_name(field: str, question: str) -> str:
    label = _metric_label(field, question).strip()
    if not label:
        return "result"
    return " ".join(word if (word.isupper() and len(word) > 1) else word.lower() for word in label.split())


def _internal_field(field: str) -> bool:
    return re.sub(r"[^a-z0-9]", "", str(field).casefold()) in {
        "sourceid", "databaseid", "connectionid", "sourcekey", "recordid"
    }


_NON_ENTITY_WORDS = {
    "profit", "loss", "revenue", "sales", "cost", "costs", "expense", "expenses", "expenditure",
    "spend", "spending", "amount", "value", "total", "count", "orders", "bookings", "units",
    "records", "rows", "data", "inr", "usd", "eur", "gbp", "rupee", "rupees", "dollar", "dollars",
    "euro", "euros", "pound", "pounds", "each", "all", "every",
}


def _question_entity(question: str) -> str | None:
    match = re.search(r"\b(?:from|for|of)\s+(.+?)(?:\s+\b(?:in|during|with|by)\b|[?.!,]|$)", question, re.I)
    if not match:
        return None
    value = " ".join(match.group(1).split()).strip(" '\"?.!,")
    if not value:
        return None
    lowered = value.casefold()
    if lowered in _NON_ENTITY_WORDS or re.fullmatch(r"(?:this|the|each|every|all|our|a|an)\s+\w+", lowered):
        return None
    if re.fullmatch(r"(?:indian\s+rupees?|us\s+dollars?|pounds?\s+sterling|british\s+pounds?)", lowered):
        return None
    return " ".join(word[:1].upper() + word[1:].lower() if not word.isupper() else word
                     for word in value.split())


def _subject_from_question(question: str, row: dict) -> str:
    match = re.search(
        r"\b(?:this|the)\s+(project|company|product|store|branch|region|department|client|customer|account|division|segment|campaign)\b",
        question, re.I,
    )
    if match:
        return f"The {match.group(1).lower()}"
    if any("project" in str(k).casefold() for k in row):
        return "The project"
    return "The result"


def _question_requests_identifier(question: str) -> bool:
    q_norm = _normalize_phrase(question).casefold()
    return bool(re.search(
        r"\b(?:id|ids|uuid|guid|code|codes|reference\s+number|serial\s+number|account\s+number|invoice\s+number)\b",
        q_norm,
    ))


_QUESTION_STOPWORDS = {
    "total", "value", "values", "amount", "amounts", "sum", "the", "what", "how", "much", "many",
    "was", "were", "is", "are", "for", "from", "of", "in", "by", "on", "to", "and", "or", "with",
    "each", "every", "all", "per", "show", "tell", "me", "give", "list", "compare", "comparison",
    "calculate", "compute", "find", "between", "across", "among", "which", "who", "has", "have",
    "had", "highest", "lowest", "most", "least", "top", "bottom", "best", "worst", "maximum",
    "minimum", "average", "avg", "actual", "current", "present", "now", "record", "records",
    "data", "table", "project", "projects", "customer", "customers", "company", "companies",
    "region", "regions", "store", "stores", "branch", "branches", "product", "products",
    "item", "items", "entity", "entities", "department", "departments",
}


def _column_tokens(text: str) -> set[str]:
    norm = _normalize_phrase(text).casefold()
    return {w for w in re.findall(r"[a-z0-9]+", norm) if len(w) > 1}


def _detect_missing_requested_metrics(
    columns: list[str],
    question: str,
    semantics: dict[str, dict[str, str]],
) -> list[str]:
    """Detect when a user explicitly asks for a well-known metric or calculation that is absent from the returned columns."""
    if not question or not question.strip() or not columns:
        return []
    q_norm = _normalize_phrase(question).casefold()
    col_norms = [_normalize_phrase(c).casefold() for c in columns]
    all_col_words = {w for c in col_norms for w in re.findall(r"[a-z0-9]+", c)}
    sem_types = {semantics.get(str(c), {}).get("type", "unknown") for c in columns}
    sem_roles = {semantics.get(str(c), {}).get("role", "") for c in columns}

    missing: list[str] = []
    # Check explicit named metric concepts in the question against returned columns
    concept_checks = [
        ("profit", r"\b(?:profit|profits|net\s+income|earnings)\b", lambda: "profit" in sem_roles or "profit" in all_col_words or "earnings" in all_col_words),
        ("refund amount", r"\b(?:refund|refunds)\b", lambda: "refund" in all_col_words or "refunds" in all_col_words),
        ("cancellation amount", r"\b(?:cancellation|cancellations|cancelled)\b", lambda: bool({"cancellation", "cancellations", "cancelled", "cancel"} & all_col_words)),
        ("discount", r"\b(?:discount|discounts)\b", lambda: bool({"discount", "discounts"} & all_col_words)),
        ("cost", r"\b(?:cost|costs|expense|expenses|expenditure|expenditures)\b", lambda: "cost" in sem_roles or bool({"cost", "costs", "expense", "expenses", "expenditure", "expenditures", "spend"} & all_col_words)),
    ]
    for label, pattern, present_fn in concept_checks:
        if re.search(pattern, q_norm) and not present_fn():
            missing.append(label)
    return missing


def _derive_percentage_change(
    row: dict,
    numeric_cols: list[str],
    question: str,
    semantics: dict[str, dict[str, str]],
) -> tuple[str, str, Decimal] | None:
    """Deterministically compute percentage change when requested by the question and base/target columns exist."""
    q_norm = _normalize_phrase(question).casefold()
    if not re.search(r"\b(?:percentage|percent|pct)\s+(?:increase|decrease|change|growth|difference|diff)\b", q_norm):
        return None
    # If a percentage column is already returned in the row with a non-null number, no need to synthesize one
    for col in numeric_cols:
        if semantics.get(str(col), {}).get("type") in {"percentage", "percentage_fraction"} and _is_number(row.get(col)):
            return None
    non_id_cols = [
        c for c in numeric_cols
        if semantics.get(str(c), {}).get("type") not in {"identifier", "percentage", "percentage_fraction", "count"}
        and _is_number(row.get(c))
    ]
    if len(non_id_cols) < 2:
        return None
    # Prefer launch/initial/original/previous/old as base and current/latest/actual/new/ending as target
    base_col = next((c for c in non_id_cols if re.search(r"\b(?:launch|initial|base|original|opening|start|previous|prior|old|first)\b", _normalize_phrase(c), re.I)), non_id_cols[0])
    target_col = next((c for c in non_id_cols if c != base_col and re.search(r"\b(?:current|latest|present|closing|end|ending|new|final)\b", _normalize_phrase(c), re.I)), None)
    if target_col is None:
        target_col = next((c for c in non_id_cols if c != base_col), None)
    if not base_col or not target_col:
        return None
    base_dec = _to_decimal(row.get(base_col))
    target_dec = _to_decimal(row.get(target_col))
    if base_dec is None or target_dec is None or base_dec == 0:
        return None
    pct = ((target_dec - base_dec) / abs(base_dec)) * Decimal(100)
    return base_col, target_col, pct


def _select_question_metrics(
    numeric: list[tuple[str, object]],
    question: str,
    semantics: dict[str, dict[str, str]] | None = None,
) -> list[tuple[str, object]]:
    """Select the metric column(s) that match the user's question when auxiliary columns are also returned."""
    if not numeric:
        return numeric
    resolved = semantics or column_semantics({"rows": [dict(numeric)]}, question)
    asks_id = _question_requests_identifier(question)
    non_id_numeric = [
        (field, val) for field, val in numeric
        if resolved.get(str(field), {}).get("type") != "identifier"
    ]
    working_numeric = numeric if asks_id or not non_id_numeric else non_id_numeric
    if len(working_numeric) <= 1 or not question.strip():
        return working_numeric

    q_norm = _normalize_phrase(question).casefold()
    q_tokens = _column_tokens(q_norm) - _QUESTION_STOPWORDS

    # Score every candidate column by direct token overlap with the question
    token_matched: list[tuple[str, object]] = []
    for field, val in working_numeric:
        f_norm = _normalize_phrase(field).casefold()
        f_tokens = (_column_tokens(f_norm) - {"total", "value", "values", "amount", "amounts", "sum", "avg", "average", "actual", "current"})
        sem_type = resolved.get(str(field), {}).get("type", "unknown")
        if f_tokens & q_tokens:
            token_matched.append((field, val))
        elif sem_type in {"percentage", "percentage_fraction"} and re.search(r"\b(?:percentage|percent|pct|margin|rate|growth|increase|decrease|change)\b", q_norm):
            token_matched.append((field, val))

    asks_profit_loss = bool(re.search(r"\b(?:profit|profits|loss|losses|break[- ]?even|net\s+income|earnings)\b", q_norm))
    asks_cost = bool(re.search(r"\b(?:cost|costs|expense|expenses|expenditure|expenditures|spend|spent|spending)\b", q_norm))
    asks_margin_pct = bool(re.search(r"\b(?:margin|percentage|percent|pct|rate|ratio)\b", q_norm))
    asks_count = bool(
        re.search(r"\b(?:how\s+many|number\s+of|num\s+of|count\s+of|counts?|orders?|bookings?|units?|quantity|volume|transactions?|customers?|employees?)\b", q_norm)
    ) and not bool(re.search(r"\b(?:average|avg)\s+booking\s+(?:bsp|price|rate|value|amount)\b", q_norm))
    # Remove "number of sales" / "count of sales" / "how many sales" before checking if monetary sales/revenue was requested
    q_without_sales_count = re.sub(r"\b(?:number\s+of|num\s+of|count\s+of|how\s+many)\s+sales\b", " ", q_norm)
    asks_revenue = bool(re.search(r"\b(?:revenue|revenues|sales|turnover|income)\b", q_without_sales_count))

    any_concept_asked = asks_profit_loss or asks_cost or asks_margin_pct or asks_count or asks_revenue
    matched: list[tuple[str, object]] = []
    if any_concept_asked:
        for field, val in working_numeric:
            sem = resolved.get(str(field), {})
            sem_type = sem.get("type", "unknown")
            role = sem.get("role", "")
            f_norm = _normalize_phrase(field).casefold()
            if sem_type == "count":
                if asks_count:
                    matched.append((field, val))
                elif "sales" in f_norm and asks_revenue and not any(
                    resolved.get(str(other), {}).get("role") == "revenue" for other, _ in working_numeric
                ):
                    matched.append((field, val))
            elif sem_type in {"percentage", "percentage_fraction", "ratio"}:
                if asks_margin_pct:
                    matched.append((field, val))
            elif sem_type == "currency":
                if role in {"profit", "loss"} and asks_profit_loss:
                    matched.append((field, val))
                elif role == "revenue" and asks_revenue:
                    matched.append((field, val))
                elif role == "cost" and asks_cost:
                    matched.append((field, val))
                elif role == "per_unit_monetary" and (asks_revenue or asks_profit_loss or "per " in q_norm):
                    matched.append((field, val))
                elif role == "monetary":
                    f_words = set(re.findall(r"[a-z0-9]+", f_norm)) - {"total", "value", "amount", "sum"}
                    if f_words & set(re.findall(r"[a-z0-9]+", q_norm)):
                        matched.append((field, val))
            else:
                f_words = set(re.findall(r"[a-z0-9]+", f_norm)) - {"total", "value", "amount", "sum"}
                if f_words & set(re.findall(r"[a-z0-9]+", q_norm)):
                    matched.append((field, val))

    if token_matched or matched:
        combined: list[tuple[str, object]] = []
        seen_fields: set[str] = set()
        for field, val in token_matched + matched:
            if field not in seen_fields:
                seen_fields.add(field)
                combined.append((field, val))
        # When comparing or calculating across non-count metrics, exclude auxiliary count columns unless explicitly asked for counts
        if not asks_count and any(resolved.get(str(f), {}).get("type") != "count" for f, _ in combined):
            filtered = [
                (f, v) for f, v in combined
                if resolved.get(str(f), {}).get("type") != "count"
                or any(tok in q_tokens for tok in ("count", "counts", "number", "quantity", "qty", "units"))
            ]
            if filtered:
                return filtered
        return combined

    return working_numeric


def _direct_metric_answer(row: dict, question: str, numeric: list[tuple[str, object]], entity: str | None,
                          semantics: dict[str, dict[str, str]] | None = None) -> str | None:
    selected = _select_question_metrics(numeric, question, semantics)
    if len(selected) != 1:
        return None
    field, value = selected[0]
    field_lower = _normalize_phrase(field).casefold()
    q_lower = question.casefold()
    sem = (semantics or {}).get(str(field), {})
    if sem.get("type") in {"percentage", "percentage_fraction", "ratio", "count", "identifier", "date", "duration", "score", "measurement"}:
        return None
    is_profit_col = "profit" in field_lower or (_GENERIC_METRIC_COL.match(field_lower) and "profit" in q_lower)
    is_loss_col = ("loss" in field_lower and "profit" not in field_lower) or (_GENERIC_METRIC_COL.match(field_lower) and "loss" in q_lower and "profit" not in q_lower)
    if not (is_profit_col or is_loss_col):
        return None
    dec = _to_decimal(value)
    if dec is None:
        return None
    subject = entity or _subject_from_question(question, row)
    if dec == 0:
        return f"{subject} broke even, with no profit or loss."
    display = _semantic_value(abs(dec), sem or {"type": "currency"})
    if is_loss_col:
        return f"{subject} incurred a loss of {display}."
    estimated_row = any("estimated" in str(key).casefold() for key in row) or "estimated" in q_lower
    estimated_field = "estimated" in field_lower or "estimated" in q_lower
    metric_kind = "estimated " if estimated_row else ""
    if dec < 0:
        sales = next(((key, item) for key, item in row.items()
                      if _is_number(item) and re.search(r"\b(?:sales|revenue|value)\b", str(key), re.I)), None)
        costs = next(((key, item) for key, item in row.items()
                      if _is_number(item) and "cost" in str(key).casefold()), None)
        if sales and costs:
            answer = f"{subject} recorded an estimated loss of {display}." if estimated_row else f"{subject} recorded a loss of {display}."
            answer += f" Its {metric_kind}costs exceeded its total sales value by this amount."
            return answer
        if "loss" in q_lower and not entity:
            return f"{subject} incurred a loss of {display}."
        return f"{subject} recorded an estimated loss of {display}." if estimated_field else f"{subject} recorded a loss of {display}."
    return (f"{subject} recorded an estimated profit of {display}."
            if estimated_field else f"{subject} recorded a profit of {display}.")


def _verb_for(label: str, question: str) -> str:
    plural = label.lower().endswith("s") and not label.lower().endswith(("ss", "sales"))
    past = bool(re.search(r"\b(?:was|were|did|had|made|spent|incurred|generated)\b", question, re.I))
    if plural:
        return "were" if past else "are"
    return "was" if past else "is"


def _join_clauses(clauses: list[str]) -> str:
    if not clauses:
        return ""
    if len(clauses) == 1:
        return clauses[0]
    if len(clauses) == 2:
        return f"{clauses[0]} and {clauses[1]}"
    return ", ".join(clauses[:-1]) + f", and {clauses[-1]}"


def _compose_multi_metric_sentence(
    metric_items: list[tuple[str, object]],
    entity: str | None,
    question: str,
    row: dict,
    semantics: dict[str, dict[str, str]],
) -> str:
    subject = entity or _subject_from_question(question, row)
    count_phrases: list[str] = []
    outcome_entries: list[tuple[int, str, bool]] = []  # (sort_order, phrase, is_negative_or_cost)

    for field, value in metric_items:
        sem = semantics.get(str(field), {})
        sem_type = sem.get("type", "unknown")
        role = sem.get("role", "")
        f_norm = _normalize_phrase(field).casefold()
        dec = _to_decimal(value)
        formatted = _semantic_value(value, sem)

        if sem_type == "count":
            unit = sem.get("unit") or _extract_count_unit(f_norm)
            if unit and not unit.startswith("per "):
                if dec == Decimal(1) and unit.endswith("s") and len(unit) > 2:
                    unit = unit[:-1]
                count_phrases.append(f"{formatted} {unit}")
            else:
                label = _statement_name(field, question)
                count_phrases.append(f"a {label} of {formatted}")
            continue

        if sem_type == "currency" and (role in {"profit", "loss"} or "profit" in f_norm or "loss" in f_norm):
            est = "estimated " if "estimated" in f_norm else ""
            if dec is not None and dec == 0:
                outcome_entries.append((3, "break-even (no profit or loss)", False))
            elif role == "loss" or (dec is not None and dec < 0):
                disp = _semantic_value(abs(dec) if dec is not None else value, sem)
                article = "an" if est else "a"
                outcome_entries.append((3, f"{article} {est}loss of {disp}", True))
            else:
                disp = _semantic_value(dec if dec is not None else value, sem)
                article = "an" if est else "a"
                outcome_entries.append((3, f"{article} {est}profit of {disp}", False))
            continue

        if sem_type == "currency" and (role == "revenue" or re.search(r"\b(?:revenue|sales|turnover|income)\b", f_norm)):
            label = _statement_name(field, question)
            outcome_entries.append((1, f"{label} of {formatted}", False))
            continue

        if sem_type == "currency" and (role == "cost" or re.search(r"\b(?:cost|costs|expense|expenses|expenditure|spend|spending)\b", f_norm)):
            label = _statement_name(field, question)
            outcome_entries.append((2, f"{label} of {formatted}", True))
            continue

        label = _statement_name(field, question)
        if sem_type in {"percentage", "percentage_fraction"}:
            article = "a " if not label.startswith(("the ", "a ", "an ", "total ")) else ""
            outcome_entries.append((4, f"{article}{label} of {formatted}", False))
        else:
            outcome_entries.append((5, f"{label} of {formatted}", False))

    outcome_entries.sort(key=lambda item: item[0])
    outcome_phrases = [phrase for _, phrase, _ in outcome_entries]
    has_loss_or_cost = any(neg for _, _, neg in outcome_entries)

    if count_phrases and outcome_phrases:
        joined_counts = _join_clauses(count_phrases)
        joined_outcomes = _join_clauses(outcome_phrases)
        connector = "with" if has_loss_or_cost and not any(order == 1 for order, _, _ in outcome_entries) else "generating"
        return f"{subject} recorded {joined_counts}, {connector} {joined_outcomes}."
    if count_phrases:
        return f"{subject} recorded {_join_clauses(count_phrases)}."
    if outcome_phrases:
        return f"{subject} recorded {_join_clauses(outcome_phrases)}."
    return f"The query returned one record for {subject}."


def _describe_single(row: dict, question: str, semantics: dict[str, dict[str, str]] | None = None) -> str:
    resolved_semantics = semantics or column_semantics({"rows": [row]}, question)
    visible = [(k, v) for k, v in row.items() if not _internal_field(k) and not _is_currency_meta_column(k)]
    if not visible:
        return "The query returned no user-facing metric value."
    missing_metrics = _detect_missing_requested_metrics([k for k, _ in visible], question, resolved_semantics)
    numeric = [(k, v) for k, v in visible if _is_number(v)]
    dimensions = [
        (k, v) for k, v in visible
        if not _is_number(v) and v is not None and resolved_semantics.get(str(k), {}).get("type") != "identifier"
    ] or [(k, v) for k, v in visible if not _is_number(v) and v is not None]
    null_metrics = [k for k, v in visible if v is None]
    entity = str(dimensions[0][1]) if dimensions else _question_entity(question)
    if missing_metrics and not _select_question_metrics(numeric, question, resolved_semantics):
        missing_str = ", ".join(missing_metrics)
        return f"The requested metric ({missing_str}) could not be determined because it is absent from the returned query results."
    if not numeric and null_metrics:
        label = _statement_name(null_metrics[0], question)
        if entity:
            return f"No {label} data is available for **{entity}**."
        return f"No {label} value is available in the returned data."
    direct_metric = _direct_metric_answer(row, question, numeric, entity, resolved_semantics)
    if direct_metric:
        if missing_metrics:
            direct_metric += f" Note: the requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return direct_metric
    selected_numeric = _select_question_metrics(numeric, question, resolved_semantics)
    derived_pct = _derive_percentage_change(row, [k for k, _ in selected_numeric], question, resolved_semantics)
    if derived_pct is not None:
        _, _, pct_val = derived_pct
        pct_label = "percentage increase" if pct_val >= 0 else "percentage change"
        selected_numeric = list(selected_numeric) + [(pct_label, pct_val)]
        resolved_semantics = {**resolved_semantics, pct_label: {"type": "percentage", "role": "percentage", "unit": "%"}}
    if len(visible) == 1 and len(numeric) == 1:
        field, value = numeric[0]
        sem = resolved_semantics.get(str(field), {})
        label = _statement_name(field, question)
        verb = _verb_for(label, question)
        if entity:
            ans = f"The {label} for **{entity}** {verb} **{_semantic_value(value, sem)}**."
        else:
            ans = f"The {label} {verb} **{_semantic_value(value, sem)}**."
        if missing_metrics:
            ans += f" The requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return ans
    if len(selected_numeric) == 1 and (1 <= len(dimensions) <= 3 or entity):
        metric, value = selected_numeric[0]
        sem = resolved_semantics.get(str(metric), {})
        scope = ", ".join(str(v) for _, v in dimensions) if dimensions else str(entity)
        label = _statement_name(metric, question)
        verb = _verb_for(label, question)
        ans = f"The {label} for **{scope}** {verb} **{_semantic_value(value, sem)}**."
        if missing_metrics:
            ans += f" The requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return ans
    if len(selected_numeric) == 1 and not dimensions:
        metric, value = selected_numeric[0]
        sem = resolved_semantics.get(str(metric), {})
        label = _statement_name(metric, question)
        verb = _verb_for(label, question)
        ans = f"The {label} {verb} **{_semantic_value(value, sem)}**."
        if missing_metrics:
            ans += f" The requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return ans
    if len(visible) <= 8 or len(selected_numeric) >= 2:
        metric_items = selected_numeric if len(selected_numeric) >= 2 else [
            (k, v) for k, v in visible
            if (k, v) not in dimensions[:1] and resolved_semantics.get(str(k), {}).get("type") != "identifier"
        ]
        if not metric_items:
            metric_items = visible
        ans = _compose_multi_metric_sentence(metric_items, entity, question, row, resolved_semantics)
        if missing_metrics:
            ans += f" The requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return ans
    return f"The query returned one record with {len(visible):,} fields. See the table for details."


def _describe_group(rows: list[dict], question: str, *, truncated: bool,
                    semantics: dict[str, dict[str, str]] | None = None) -> str | None:
    # Only rank by a numeric *result column*, not by row order; SQL ORDER BY
    # need not have been present in the generated query.
    if not rows or len(rows) > 50 or not all(isinstance(r, dict) for r in rows):
        return None
    resolved_semantics = semantics or column_semantics({"rows": rows}, question)
    keys = [k for k in rows[0].keys() if not _internal_field(k) and not _is_currency_meta_column(k)]
    missing_metrics = _detect_missing_requested_metrics(keys, question, resolved_semantics)
    asks_id = _question_requests_identifier(question)
    number_keys = [
        k for k in keys
        if any(_is_number(r.get(k)) for r in rows)
        and all(_is_number(r.get(k)) or r.get(k) is None for r in rows)
    ]
    non_id_number_keys = [
        k for k in number_keys
        if resolved_semantics.get(str(k), {}).get("type") != "identifier"
    ]
    effective_number_keys = number_keys if asks_id or not non_id_number_keys else non_id_number_keys
    category_keys = [
        k for k in keys
        if k not in number_keys
        and resolved_semantics.get(str(k), {}).get("type") != "identifier"
        and any(r.get(k) is not None and not _is_number(r.get(k)) for r in rows)
    ] or [
        k for k in keys
        if k not in number_keys and any(r.get(k) is not None and not _is_number(r.get(k)) for r in rows)
    ]
    if not effective_number_keys or not (1 <= len(category_keys) <= 2):
        if missing_metrics:
            return f"The requested metric ({', '.join(missing_metrics)}) could not be determined because it is absent from the returned query results."
        return None
    selected_keys = [
        k for k, _ in _select_question_metrics([(k, 0) for k in effective_number_keys], question, resolved_semantics)
    ]
    if not selected_keys:
        selected_keys = effective_number_keys

    # Check if question asks for percentage change/increase and we can derive it deterministically across rows
    derived_pct_col = None
    row_derived_pcts: dict[int, Decimal] = {}
    for idx, r in enumerate(rows):
        derived = _derive_percentage_change(r, selected_keys, question, resolved_semantics)
        if derived is not None:
            _, _, pct_val = derived
            row_derived_pcts[idx] = pct_val
            derived_pct_col = "percentage increase"

    if len(selected_keys) > 1 and len(rows) <= 5:
        # Multi-entity, multi-metric summary
        row_summaries = []
        for idx, r in enumerate(rows):
            entity_label = ", ".join(str(r.get(k, "N/A")) for k in category_keys)
            metric_parts = [
                f"{_human_label(m)} of **{_semantic_value(r.get(m), resolved_semantics.get(str(m)))}**"
                for m in selected_keys
            ]
            if idx in row_derived_pcts:
                metric_parts.append(
                    f"percentage increase of **{_semantic_value(row_derived_pcts[idx], {'type': 'percentage', 'unit': '%'})}**"
                )
            if asks_id:
                id_parts = [
                    f"{_human_label(id_col)} **{r.get(id_col)}**"
                    for id_col in keys
                    if resolved_semantics.get(str(id_col), {}).get("type") == "identifier"
                    and id_col not in selected_keys and id_col not in category_keys and r.get(id_col) is not None
                ]
                metric_parts = id_parts + metric_parts
            metrics_str = ", ".join(metric_parts)
            row_summaries.append(f"**{entity_label}** ({metrics_str})")
        prefix = "Among the displayed rows: " if truncated else "Across the returned results: "
        ans = prefix + "; ".join(row_summaries) + "."
        if missing_metrics:
            ans += f" Note: the requested {', '.join(missing_metrics)} could not be determined from the returned columns."
        return ans

    if len(selected_keys) > 1 and len(rows) > 5:
        # Summarize multi-row, multi-metric comparison across >5 rows concisely (1-3 sentences)
        primary_metric = next(
            (k for k in selected_keys if resolved_semantics.get(str(k), {}).get("type") in {"percentage", "percentage_fraction"}),
            selected_keys[-1],
        )
        valid_primary = [r for r in rows if _is_number(r.get(primary_metric))]
        if valid_primary:
            high_r = max(valid_primary, key=lambda r: float(_to_decimal(r[primary_metric]) or 0))
            low_r = min(valid_primary, key=lambda r: float(_to_decimal(r[primary_metric]) or 0))
            high_ent = ", ".join(str(high_r.get(k, "N/A")) for k in category_keys)
            low_ent = ", ".join(str(low_r.get(k, "N/A")) for k in category_keys)
            high_details = ", ".join(
                f"{_human_label(m)} **{_semantic_value(high_r.get(m), resolved_semantics.get(str(m)))}**"
                for m in selected_keys if high_r.get(m) is not None
            )
            low_details = ", ".join(
                f"{_human_label(m)} **{_semantic_value(low_r.get(m), resolved_semantics.get(str(m)))}**"
                for m in selected_keys if low_r.get(m) is not None
            )
            prefix = f"Across the {len(rows)} displayed records, " if truncated else f"Across all {len(rows)} returned records, "
            ans = (
                f"{prefix}**{high_ent}** leads on {_statement_name(primary_metric, question)} ({high_details}), "
                f"while **{low_ent}** is lowest ({low_details})."
            )
            if missing_metrics:
                ans += f" The requested {', '.join(missing_metrics)} could not be determined from the returned columns."
            return ans

    metric = selected_keys[0]
    valid_rows = [r for r in rows if _is_number(r.get(metric))]
    if not valid_rows:
        return None
    asks_lowest = bool(re.search(r"\b(lowest|least|minimum|bottom|smallest|worst)\b", question, re.I))
    asks_highest = bool(re.search(r"\b(highest|most|maximum|top|largest|biggest|best)\b", question, re.I))
    highest_row = max(valid_rows, key=lambda r: float(_to_decimal(r[metric]) or 0))
    lowest_row = min(valid_rows, key=lambda r: float(_to_decimal(r[metric]) or 0))
    sem = resolved_semantics.get(str(metric))
    prefix = "Among the displayed rows, " if truncated else "Among the returned results, "
    if (asks_highest and asks_lowest or ( not asks_highest and not asks_lowest )) and len(valid_rows) >= 2 and highest_row != lowest_row:
        high_entity = ", ".join(str(highest_row[k]) for k in category_keys)
        low_entity = ", ".join(str(lowest_row[k]) for k in category_keys)
        sentence = (
            f"{prefix}**{high_entity}** has the highest {_statement_name(metric, question)} at "
            f"**{_semantic_value(highest_row[metric], sem)}**, while **{low_entity}** has the lowest at "
            f"**{_semantic_value(lowest_row[metric], sem)}**."
        )
    else:
        chosen = lowest_row if asks_lowest else highest_row
        entity = ", ".join(str(chosen[k]) for k in category_keys)
        direction = "lowest" if asks_lowest else "highest"
        sentence = (
            f"{prefix}**{entity}** has the {direction} {_statement_name(metric, question)} at "
            f"**{_semantic_value(chosen[metric], sem)}**."
        )
    if len(rows) <= 3:
        breakdown = "; ".join(
            f"{', '.join(str(r.get(k, 'N/A')) for k in category_keys)}: {_semantic_value(r.get(metric), sem)}"
            for r in rows
        )
        sentence += f" Breakdown: {breakdown}."
    if missing_metrics:
        sentence += f" Note: the requested {', '.join(missing_metrics)} could not be determined from the returned columns."
    return sentence


def deterministic_answer(result: dict, question: str = "") -> str:
    rows = result.get("rows") or []
    total = result.get("total_row_count", len(rows))
    semantics = column_semantics(result, question)
    asks_id = _question_requests_identifier(question)
    columns = [str(c) for c in (result.get("columns") or (list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []))]
    missing_metrics = _detect_missing_requested_metrics(columns, question, semantics)
    if rows and missing_metrics:
        # Check if the question specifically asked ONLY for the missing metric(s) and none of the returned non-id columns match the question
        q_norm = _normalize_phrase(question).casefold()
        q_tokens = _column_tokens(q_norm) - _QUESTION_STOPWORDS
        non_id_cols = [c for c in columns if semantics.get(str(c), {}).get("type") != "identifier" and not _internal_field(c)]
        has_any_overlap = any(
            (_column_tokens(c) - _QUESTION_STOPWORDS) & q_tokens
            for c in non_id_cols
        )
        if not has_any_overlap:
            return f"The requested metric ({', '.join(missing_metrics)}) could not be determined because it is absent from the returned query results."

    profile = result.get("profile") or {}
    # Only use profile["groups"] when the result is actually paginated or too large for direct row-level summarization,
    # and never aggregate over identifier columns.
    if profile.get("groups") and (total > len(rows) or len(rows) > 50 or not rows):
        raw_numeric = [name for name, info in (profile.get("columns") or {}).items()
                       if info.get("min") is not None and info.get("max") is not None]
        non_id_numeric = [name for name in raw_numeric if semantics.get(str(name), {}).get("type") != "identifier"]
        numeric = raw_numeric if asks_id or not non_id_numeric else non_id_numeric
        selected_profile_metrics = [
            name for name, _ in _select_question_metrics([(n, 0) for n in numeric], question, semantics)
        ] or numeric
        candidates = [
            (name, groups) for name, groups in profile["groups"].items()
            if semantics.get(str(name), {}).get("type") != "identifier"
            and any(not _is_number(item.get("value")) for item in groups)
        ] or [
            (name, groups) for name, groups in profile["groups"].items()
            if any(not _is_number(item.get("value")) for item in groups)
        ] or list(profile["groups"].items())
        group_name, groups = min(candidates, key=lambda item: len(item[1]))
        metric = next((name for name in selected_profile_metrics if any(name in item.get("sums", {}) for item in groups)), None)
        if metric:
            sem = semantics.get(str(metric))
            ranked = sorted(groups, key=lambda item: item.get("sums", {}).get(metric, 0), reverse=True)
            high, low = ranked[0], ranked[-1]
            summary = (f"The returned result contains **{total:,}** records grouped by **{_human_label(group_name)}**. "
                       f"Across the returned data, **{high['value']}** has the highest total "
                       f"{_statement_name(metric, question)} at **{_semantic_value(high['sums'][metric], sem)}**")
            if high["value"] != low["value"]:
                summary += (f", while **{low['value']}** has the lowest at **{_semantic_value(low['sums'][metric], sem)}**")
            return summary + "."
    if result.get("pagination") and total > len(rows):
        return f"The query matched **{total:,}** records. Browse the result pages or export the complete result."
    if not rows:
        return "No matching data was found for this question."
    if result.get("metadata"):
        return f"Found **{len(rows):,}** matching metadata records. See the table for details."
    if len(rows) == 1 and isinstance(rows[0], dict):
        return _describe_single(rows[0], question, semantics)
    summary = _describe_group(rows, question, truncated=bool(result.get("truncated")), semantics=semantics)
    if summary:
        return summary
    count = result.get("row_count", len(rows))
    if result.get("truncated"):
        return f"The query returned **{_human_value(count)}** matching records. The table displays a limited preview, so conclusions about all records would be premature."
    return f"The query returned **{_human_value(count)}** matching records. The results are shown in the table below."


# This classifier is question-intent driven, never tied to dataset/table/column names.
_ANALYTICAL_INTENT = re.compile(
    r"\b(trend|trends|pattern|patterns|anomal(?:y|ies)|volatil(?:ity|e)|"
    r"fluctuat\w*|correlat\w*|explain|insight|insights|compare|comparison|"
    r"growth|declin\w*|change\w*|seasonal\w*|why|relationship|breakdown)\b", re.I
)


def needs_local_explanation(question: str, result: dict) -> bool:
    """Only route genuinely analytical *complete* result sets to local AI.

    Larger/truncated results get an honest deterministic summary; never send
    just the first few rows as though they represented the complete result.
    """
    rows = result.get("rows") or []
    if result.get("metadata") or result.get("truncated") or result.get("total_row_count", len(rows)) > len(rows) or not 3 <= len(rows) <= 20:
        return False
    if not _ANALYTICAL_INTENT.search(question):
        return False
    return any(_is_number(v) for row in rows if isinstance(row, dict) for v in row.values())


# "1.2M", "3k", "2 million": non-Indian scales without grounding support; lakh/crore are verified via ResultInterpreter.
_SCALED_NUMBER = re.compile(
    r"\d(?:[\d,.]*)\s?(?:[kKmMbB]\b|thousand|million|billion|trillion)", re.I)
_NUMBER = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?(?![\w.])")


def _grounded_numbers(text: str, question: str, rows: list[dict], result: dict | None = None) -> bool:
    # Validate both exact numbers and lakh/crore compressed figures with rounding tolerance;
    # reject non-Indian scales ("1.2M", "3k", "2 million").
    if _SCALED_NUMBER.search(text):
        return False
    try:
        from agent.gemini_qwen_pipeline import ResultInterpreter
        return ResultInterpreter._grounded(text, question, rows, result)
    except Exception:
        allowed = set()
        for item in _NUMBER.findall(question):
            allowed.add(_canonical_number(item))
        for row in rows:
            for value in row.values():
                if value is None:
                    continue
                for item in _NUMBER.findall(str(value)):
                    allowed.add(_canonical_number(item))
        allowed.add(str(len(rows)))
        return all(_canonical_number(n) in allowed for n in _NUMBER.findall(text))


def _canonical_number(value: str) -> str:
    try:
        return str(Decimal(value.replace(",", "")).normalize())
    except Exception:
        return value


def format_answer(result: dict, question: str = "",
                  local_explainer: Callable[[str, str], str] | None = None) -> str:
    """Automatic hybrid: deterministic whenever possible; local AI for analysis.

    No network API and no extra Ollama call are required for normal scalar,
    ranking, or simple grouped results. AI failures are never fatal to results.
    """
    fallback = deterministic_answer(result, question)
    if not local_explainer or not needs_local_explanation(question, result):
        return fallback
    rows = result.get("rows") or []
    system = (
        "You are a precise data analyst writing a short natural-language answer. "
        "Use ONLY the supplied query rows and question. Do not invent numbers, "
        "units, currencies, causal explanations, unmeasured trends, or unseen data. "
        "Do not mention SQL. Be concise (1-3 sentences). "
        "Avoid calculations that are not already present as values. "
        "If the provided results are inconclusive, say so."
    )
    user = json.dumps({"question": question, "query_rows": rows}, default=str, ensure_ascii=False)
    try:
        proposed = local_explainer(system, user).strip()
        if (not proposed or len(proposed) > 1000 or "```" in proposed or
                not _grounded_numbers(proposed, question, rows, result)):
            _LOG.info("answer_explanation_rejected reason=ungrounded_or_invalid")
            return fallback
        return proposed
    except Exception as exc:
        _LOG.warning("answer_explanation_failed error_type=%s", type(exc).__name__)
        return fallback


def resolve_widget_column_semantics(widget: dict, *, preserve_existing: bool = True) -> dict[str, dict]:
    """Compute complete widget column_semantics including default display currency (e.g. INR) for monetary columns.

    Matches `web_api.currency.presentation_context()` so dashboard widgets receive the same currency
    metadata contract as ordinary chat responses while preserving explicit overrides and unknown provenance.
    """
    rows = widget.get("display_rows") or widget.get("rows") or []
    columns = widget.get("columns") or (list(rows[0]) if rows and isinstance(rows[0], dict) else [])
    question = str(widget.get("question") or widget.get("title") or "")
    existing = widget.get("column_semantics") if (preserve_existing and isinstance(widget.get("column_semantics"), dict)) else {}
    # Guard: if a column name itself explicitly names a source currency (e.g. total_sale_value_inr)
    # and cached/persisted semantics contradict it with a previously converted currency, trust the column name!
    sanitized_existing: dict[str, dict] = {}
    for col, sem in existing.items():
        if not isinstance(sem, dict):
            continue
        col_curr_match = _COLUMN_CURRENCY.search(str(col))
        if col_curr_match and sem.get("type") == "currency" and sem.get("currency"):
            explicit_col_curr = col_curr_match.group(1).upper()
            if str(sem["currency"]).upper() != explicit_col_curr and not widget.get("display_rows"):
                cleaned = dict(sem)
                cleaned["currency"] = explicit_col_curr
                sanitized_existing[col] = cleaned
                continue
        sanitized_existing[col] = sem

    inferred = column_semantics(
        {
            "rows": rows,
            "columns": columns,
            "sql": widget.get("sql"),
            "dialect": widget.get("dialect"),
            "column_semantics": sanitized_existing,
        },
        question=question,
    )
    resolved: dict[str, dict] = {}
    for col, sem in inferred.items():
        entry = dict(sem)
        if entry.get("type") == "currency" and not entry.get("currency") and not entry.get("currency_unknown"):
            curr = _resolve_display_currency(entry)
            if curr:
                entry["currency"] = curr
        resolved[col] = entry
    return resolved


def public_dashboard(dashboard: dict | None) -> dict | None:
    """Expose a sanitized, frontend-ready dashboard payload without internal model/retry artifacts."""
    if not isinstance(dashboard, dict) or not dashboard.get("dashboard_id"):
        return None
    widgets_out = []
    for w in dashboard.get("widgets") or []:
        if not isinstance(w, dict):
            continue
        is_sheet = w.get("source_kind") == "spreadsheet"
        raw_sql = w.get("sql") if not is_sheet and w.get("status") != "error" else None
        exec_sql = w.get("executable_sql") if not is_sheet and w.get("status") != "error" else None
        if raw_sql and not exec_sql:
            try:
                from agent.sql_dialect import render_executable_sql
                rendered = render_executable_sql(
                    raw_sql,
                    list(w.get("sql_parameters") or []),
                    dialect=str(w.get("dialect") or "mysql"),
                )
                exec_sql = rendered["executable_sql"]
            except Exception:
                exec_sql = raw_sql
        resolved_semantics = resolve_widget_column_semantics(w)
        widgets_out.append({
            "id": str(w.get("id") or w.get("widget_key") or ""),
            "widget_type": str(w.get("widget_type") or "chart"),
            "title": str(w.get("title") or "Widget"),
            "description": str(w.get("description") or ""),
            "question": str(w.get("question") or ""),
            "source_id": w.get("source_id"),
            "source_kind": w.get("source_kind"),
            "sql": raw_sql,
            "executable_sql": exec_sql,
            "dialect": w.get("dialect") if not is_sheet else None,
            "visualization": w.get("visualization") or {"recommended": False},
            "config": w.get("config") or {},
            "layout": w.get("layout") or {"x": 0, "y": 0, "w": 6, "h": 4},
            "drilldown": w.get("drilldown") or {"enabled": False},
            "result_id": w.get("result_id"),
            "rows": w.get("rows") or [],
            "display_rows": w.get("display_rows"),
            "columns": w.get("columns") or [],
            "row_count": w.get("row_count", len(w.get("rows") or [])),
            "total_row_count": w.get("total_row_count", w.get("row_count", 0)),
            "pagination": w.get("pagination"),
            "column_semantics": resolved_semantics,
            "currency_conversion": w.get("currency_conversion"),
            "limitations": list(w.get("limitations") or []),
            "status": str(w.get("status") or "ready"),
            "error": (
                sanitize_user_message(w.get("error"), SAFE_MESSAGES["DATABASE_ERROR"])
                if w.get("error") is not None
                else None
            ),
            "snapshot_expired": bool(w.get("snapshot_expired", False)),
            "affected_filter_ids": list(w.get("affected_filter_ids") or []),
            "layer": w.get("layer"),
            "priority": w.get("priority"),
            "updated_at": w.get("updated_at"),
        })
    out = {
        "dashboard_id": str(dashboard["dashboard_id"]),
        "title": str(dashboard.get("title") or "Analytics Dashboard"),
        "description": str(dashboard.get("description") or ""),
        "version": int(dashboard.get("version") or dashboard.get("active_version") or 1),
        "active_version": int(dashboard.get("active_version") or dashboard.get("version") or 1),
        "role": str(dashboard.get("role") or "owner"),
        "chat_id": dashboard.get("chat_id"),
        "source_ids": list(dashboard.get("source_ids") or []),
        "filters": list(dashboard.get("filters") or []),
        "layout": list(dashboard.get("layout") or []),
        "widgets": widgets_out,
        "refresh_history": list(dashboard.get("refresh_history") or [])[:5],
        "created_at": dashboard.get("created_at"),
        "updated_at": dashboard.get("updated_at"),
    }
    if dashboard.get("display_currency"):
        out["display_currency"] = str(dashboard["display_currency"])
    if dashboard.get("currency_rate_date"):
        out["currency_rate_date"] = str(dashboard["currency_rate_date"])
    if isinstance(dashboard.get("currency_conversion"), dict):
        out["currency_conversion"] = dashboard["currency_conversion"]
    if dashboard.get("purpose"):
        out["purpose"] = str(dashboard["purpose"])[:240]
    if isinstance(dashboard.get("quality"), dict):
        out["quality"] = dashboard["quality"]
    if dashboard.get("request_version") is not None:
        out["request_version"] = dashboard["request_version"]
    if isinstance(dashboard.get("refresh_meta"), dict):
        out["refresh_meta"] = dashboard["refresh_meta"]
    return out


def public_result(result: dict | None) -> dict | None:
    if not isinstance(result, dict):
        return None
    # Keep model/evaluator/verifier internals in logs, not ordinary chat payloads.
    ordering_diagnostic = ("unique total ordering", "no guaranteed order", "no verified unique ordering key",
                           "exploratory preview")
    interpretation_diagnostic = "additional interpretation was unavailable; the answer is based on the returned rows."
    limitations = [item for item in (result.get("limitations") or [])
                   if not any(marker in str(item).casefold() for marker in ordering_diagnostic)
                   and interpretation_diagnostic not in str(item).casefold()]
    sql_value = result.get("sql") if not result.get("error") and result.get("source_kind") != "spreadsheet" else None
    if isinstance(sql_value, str) and sql_value.strip():
        dialect = result.get("dialect")
        sql_params = result.get("sql_parameters")
        if sql_params is None and isinstance(result.get("analysis_context"), dict):
            sql_params = result["analysis_context"].get("parameters")
        sql_params = list(sql_params) if isinstance(sql_params, (list, tuple)) else []
        executable_sql = result.get("executable_sql")
        is_parameterized = result.get("sql_is_parameterized")
        standalone_executable = result.get("sql_standalone_executable")
        conversion_note = result.get("sql_conversion_note")
        if executable_sql is None and standalone_executable is None:
            from agent.sql_dialect import render_executable_sql
            rendered = render_executable_sql(
                sql_value,
                sql_params,
                dialect=str(dialect or "mysql"),
                parameter_style=str(result.get("parameter_style") or "named"),
            )
            executable_sql = rendered["executable_sql"]
            is_parameterized = rendered["is_parameterized"]
            standalone_executable = rendered["standalone_executable"]
            conversion_note = rendered["conversion_note"]
    else:
        sql_value = None
        dialect = result.get("dialect") if result.get("source_kind") != "spreadsheet" else None
        sql_params = []
        executable_sql = None
        is_parameterized = False
        standalone_executable = False
        conversion_note = None
    has_error = bool(result.get("error"))
    safe_answer = (
        sanitize_user_message(result.get("answer"), DEFAULT_USER_ERROR)
        if has_error and result.get("answer") is not None
        else result.get("answer")
    )
    safe_description = (
        None
        if has_error
        else result.get("description")
    )
    payload = {
        "rows": result.get("rows") or [],
        "columns": result.get("columns") or [],
        "answer": safe_answer,
        "description": safe_description,
        "row_count": result.get("row_count", len(result.get("rows") or [])),
        "truncated": bool(result.get("truncated")),
        "total_row_count": result.get("total_row_count", result.get("row_count", 0)),
        "result_id": result.get("result_id"),
        "pagination": result.get("pagination"),
        "metadata": bool(result.get("metadata")),
        "sql": sql_value,
        "executable_sql": executable_sql,
        "sql_parameters": sql_params,
        "dialect": dialect,
        "source_id": result.get("source_id") or (
            result.get("analysis_context", {}).get("source_id")
            if isinstance(result.get("analysis_context"), dict) else None
        ),
        "source_label": result.get("source_label"),
        "source_kind": result.get("source_kind"),
        "sql_is_parameterized": bool(is_parameterized),
        "sql_standalone_executable": bool(standalone_executable),
        "sql_conversion_note": conversion_note,
        "clarification": result.get("clarification"),
        "limitations": limitations,
        "performance": result.get("performance"),
        "visualization": result.get("visualization") or {"recommended": False},
        "column_semantics": column_semantics(result),
        "currency_conversion": result.get("currency_conversion"),
        "display_rows": result.get("display_rows"),
        "follow_up_suggestions": [
            str(item).strip()
            for item in (result.get("follow_up_suggestions") or [])
            if isinstance(item, str) and str(item).strip()
        ][:4],
    }
    pub_dash = public_dashboard(result.get("dashboard"))
    if pub_dash is not None:
        payload["dashboard"] = pub_dash
    return payload


def public_schema(context: dict) -> dict:
    """Expose readable identifiers + advisory hints, not raw data samples."""
    sql = {}
    for db_id, metadata in (context.get("sql", {}).get("databases") or {}).items():
        raw_tables = metadata.get("tables", {})
        # Column structures are passed through a strict, shallow field allowlist.
        tables = {}
        for name, definition in raw_tables.items():
            columns = {}
            for column_name, info in (definition.get("columns") or {}).items():
                if isinstance(info, dict):
                    columns[column_name] = {
                        "type": str(info.get("type", "unknown")),
                        "primary_key": bool(info.get("primary_key", info.get("pk", False))),
                        "nullable": bool(info.get("nullable", True)),
                    }
            table_entry: dict[str, Any] = {"columns": columns}
            raw_uniques = definition.get("unique_constraints")
            if isinstance(raw_uniques, list):
                valid_uniques = [
                    [str(c) for c in group if str(c) in columns]
                    for group in raw_uniques
                    if isinstance(group, (list, tuple)) and group
                ]
                valid_uniques = [g for g in valid_uniques if g]
                if valid_uniques:
                    table_entry["unique_constraints"] = valid_uniques
            tables[name] = table_entry
        # The hints are constrained by SchemaUnderstanding; still emit only
        # data that can be connected to an existing table and column.
        hinted = (metadata.get("semantic_hints") or {}).get("tables", {})
        for table, payload in tables.items():
            table_hint = hinted.get(table) or {}
            description = table_hint.get("description") if isinstance(table_hint, dict) else None
            if isinstance(description, str) and description.strip():
                payload["description"] = description[:240]
        rels_out = []
        for rel in metadata.get("relationships", []):
            if isinstance(rel, dict) and rel.get("from_table") in tables and rel.get("to_table") in tables:
                entry = {
                    "from_table": rel["from_table"],
                    "from_columns": list(rel.get("from_columns") or []),
                    "to_table": rel["to_table"],
                    "to_columns": list(rel.get("to_columns") or []),
                    "verification_status": str(rel.get("verification_status") or "verified"),
                }
                if rel.get("cardinality"):
                    entry["cardinality"] = str(rel["cardinality"])
                rels_out.append(entry)
        sql[str(db_id)] = {
            "label": str(metadata.get("label") or db_id),
            "dialect": str(metadata.get("dialect") or "sql"),
            "tables": tables,
            "relationships": rels_out,
        }
    excel = {}
    for source, metadata in (context.get("excel") or {}).items():
        # The schema model has already verified these advisory hints against
        # actual spreadsheet column names. Do not expose sample rows or values.
        sem_hints = metadata.get("semantic_hints") or {}
        table_hint_entry = ((sem_hints.get("tables") or {}).get(source) or {}) if isinstance(sem_hints, dict) else {}
        hinted_cols = {}
        if isinstance(table_hint_entry, dict) and isinstance(table_hint_entry.get("columns"), dict):
            hinted_cols.update(table_hint_entry["columns"])
        if isinstance(sem_hints, dict) and isinstance(sem_hints.get("columns"), dict):
            hinted_cols.update(sem_hints["columns"])
        table_description = (
            table_hint_entry.get("description")
            if isinstance(table_hint_entry, dict) and isinstance(table_hint_entry.get("description"), str) and table_hint_entry["description"].strip()
            else (metadata.get("description") if isinstance(metadata.get("description"), str) and metadata["description"].strip() else None)
        )
        columns = {}
        for name, info in (metadata.get("columns") or {}).items():
            column = {
                "type": str(info.get("type", "unknown"))
                if isinstance(info, dict) else str(info)
            }
            description = hinted_cols.get(name)
            if not description and isinstance(info, dict) and isinstance(info.get("description"), str) and info["description"].strip():
                description = info["description"]
            if isinstance(description, str) and description.strip():
                column["hint"] = description.strip()[:180]
            columns[name] = column
        source_file = None
        if isinstance(metadata.get("path"), str) and metadata["path"].strip():
            from pathlib import Path as _Path
            source_file = _Path(metadata["path"]).name
        elif "::" in str(source):
            source_file = str(source).split("::", 1)[0]
        sheet_name = metadata.get("sheet") or (str(source).split("::", 1)[1] if "::" in str(source) else str(source))
        excel[source] = {
            "columns": columns,
            **({"description": table_description.strip()[:240]} if table_description else {}),
            **({"source_file": source_file} if source_file else {}),
            "sheet": str(sheet_name),
        }
    return {"sql": sql, "excel": excel}
