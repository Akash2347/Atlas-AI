"""Reusable dimensional & unit compatibility engine for cross-metric comparisons.

Prevents invalid cross-metric ratios and differences (e.g., dividing a currency
total by a per-unit rate, comparing percentages with absolute quantities, mixing
different currencies or physical units, or assuming unknown units are compatible)
without hardcoding dataset- or industry-specific metric names.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

# Generic dimensional & aggregation patterns (zero industry hardcoding)
_UNIT_RATE_RE = re.compile(
    r"(?:_per_|\bper\s+|\bpsf\b|\bper\s*sq|\bunit[\s_-]*(?:price|cost|rate|value)\b|"
    r"\bavg[\s_-]*(?:price|cost|rate|value|bsp|ticket|fare|wage|salary)\b|"
    r"\baverage[\s_-]*(?:price|cost|rate|value|bsp|ticket|fare|wage|salary)\b|"
    r"\b(?:arpu|arppu|cpc|cpm|cpa|rpm|hourly[\s_-]*rate|daily[\s_-]*rate|unit[\s_-]*rate)\b)",
    re.I,
)
_PERCENT_RE = re.compile(
    r"(?:\b(?:pct|percent|percentage|ratio|margin|share|yield|rate)\b|%)",
    re.I,
)
_AVG_AGG_RE = re.compile(r"(?:\bavg\b|\baverage\b|\bmean\b|\bmedian\b|\bAVG\s*\()", re.I)
_SUM_AGG_RE = re.compile(r"(?:\btotal\b|\bsum\b|\bSUM\s*\()", re.I)
_COUNT_AGG_RE = re.compile(r"(?:\bcount\b|\bqty\b|\bquantity\b|\bunits?\b|\bCOUNT\s*\()", re.I)

_PHYSICAL_PATTERNS: list[tuple[str, re.Pattern[str], list[tuple[str, re.Pattern[str]]]]] = [
    (
        "duration",
        re.compile(r"\b(?:duration|latency|elapsed|wait[\s_-]*time|cycle[\s_-]*time|lead[\s_-]*time|runtime|uptime|downtime|hours?|hrs?|minutes?|mins?|seconds?|secs?|days?|milliseconds?|ms)\b", re.I),
        [
            ("ms", re.compile(r"\b(?:ms|millisecond|milliseconds)\b", re.I)),
            ("seconds", re.compile(r"\b(?:sec|secs|second|seconds)\b", re.I)),
            ("minutes", re.compile(r"\b(?:min|mins|minute|minutes)\b", re.I)),
            ("hours", re.compile(r"\b(?:hr|hrs|hour|hours)\b", re.I)),
            ("days", re.compile(r"\b(?:day|days)\b", re.I)),
        ],
    ),
    (
        "area",
        re.compile(r"\b(?:area|sq[\s_-]*ft|sqft|sq[\s_-]*m|sqm|acres?|hectares?)\b", re.I),
        [
            ("sqft", re.compile(r"\b(?:sq[\s_-]*ft|sqft)\b", re.I)),
            ("sqm", re.compile(r"\b(?:sq[\s_-]*m|sqm)\b", re.I)),
            ("acres", re.compile(r"\b(?:acre|acres)\b", re.I)),
            ("hectares", re.compile(r"\b(?:hectare|hectares)\b", re.I)),
        ],
    ),
    (
        "weight",
        re.compile(r"\b(?:weight|mass|kg|kilograms?|grams?|lbs?|pounds?|tons?|tonnes?|ounces?|oz)\b", re.I),
        [
            ("kg", re.compile(r"\b(?:kg|kilogram|kilograms)\b", re.I)),
            ("g", re.compile(r"\b(?:gram|grams)\b", re.I)),
            ("lb", re.compile(r"\b(?:lb|lbs|pound|pounds)\b", re.I)),
            ("ton", re.compile(r"\b(?:ton|tons|tonne|tonnes)\b", re.I)),
        ],
    ),
    (
        "temperature",
        re.compile(r"\b(?:temp|temperature|celsius|fahrenheit|kelvin)\b", re.I),
        [
            ("celsius", re.compile(r"(?:\bcelsius\b|_c\b)", re.I)),
            ("fahrenheit", re.compile(r"(?:\bfahrenheit\b|_f\b)", re.I)),
            ("kelvin", re.compile(r"\bkelvin\b", re.I)),
        ],
    ),
    (
        "distance",
        re.compile(r"\b(?:distance|mileage|km|kilometers?|miles?|meters?|metres?)\b", re.I),
        [
            ("km", re.compile(r"\b(?:km|kilometer|kilometers)\b", re.I)),
            ("miles", re.compile(r"\b(?:mile|miles)\b", re.I)),
            ("meters", re.compile(r"\b(?:meter|meters|metre|metres)\b", re.I)),
        ],
    ),
    (
        "volume",
        re.compile(r"\b(?:volume|liters?|litres?|gallons?|ml|milliliters?)\b", re.I),
        [
            ("liters", re.compile(r"\b(?:liter|liters|litre|litres)\b", re.I)),
            ("gallons", re.compile(r"\b(?:gallon|gallons)\b", re.I)),
            ("ml", re.compile(r"\b(?:ml|milliliter|milliliters)\b", re.I)),
        ],
    ),
]


@dataclass(frozen=True)
class MetricUnitProfile:
    dimension: str  # currency | unit_rate | percentage | count | duration | area | weight | temperature | distance | volume | unknown
    unit: str | None = None
    aggregation: str = "unknown"  # sum | avg | count | ratio | unknown


def _infer_aggregation(col_name: str, title: str, sql: str | None = None) -> str:
    text = f"{col_name} {title}"
    sql_text = str(sql or "")
    if _AVG_AGG_RE.search(text) or re.search(rf"\bAVG\s*\([^)]*\)\s*(?:AS\s+)?[\"`\[]?{re.escape(col_name)}\b", sql_text, re.I):
        return "avg"
    if _COUNT_AGG_RE.search(text) or re.search(rf"\bCOUNT\s*\([^)]*\)\s*(?:AS\s+)?[\"`\[]?{re.escape(col_name)}\b", sql_text, re.I):
        return "count"
    if _SUM_AGG_RE.search(text) or re.search(rf"\bSUM\s*\([^)]*\)\s*(?:AS\s+)?[\"`\[]?{re.escape(col_name)}\b", sql_text, re.I):
        return "sum"
    if _AVG_AGG_RE.search(sql_text) and not _SUM_AGG_RE.search(sql_text):
        return "avg"
    if _SUM_AGG_RE.search(sql_text) and not _AVG_AGG_RE.search(sql_text):
        return "sum"
    return "unknown"


def classify_metric_unit(
    col_name: str,
    title: str = "",
    semantics: dict[str, Any] | None = None,
    *,
    sql: str | None = None,
    currency: str | None = None,
) -> MetricUnitProfile:
    """Classify a metric's dimensional family, unit scale, and aggregation."""
    sem = semantics if isinstance(semantics, dict) else {}
    sem_type = str(sem.get("type") or "unknown").strip().lower()
    sem_curr = str(sem.get("currency") or currency or "").strip().upper() or None
    text = f"{col_name or ''} {title or ''}".replace("-", " ")
    agg = _infer_aggregation(str(col_name or ""), str(title or ""), sql)

    # 1. Unit rates (currency/value per unit/sqft/hour/item) MUST be distinguished from total currency!
    if _UNIT_RATE_RE.search(text) or (sem_type == "currency" and agg == "avg"):
        rate_unit = f"{sem_curr}_per_unit" if sem_curr else "per_unit"
        return MetricUnitProfile(dimension="unit_rate", unit=rate_unit, aggregation="avg" if agg == "unknown" else agg)

    # 2. Percentages & dimensionless ratios
    if sem_type in {"percentage", "percentage_fraction"} or (
        sem_type not in {"currency", "count"} and _PERCENT_RE.search(text)
    ):
        return MetricUnitProfile(dimension="percentage", unit="pct", aggregation="ratio")

    # 3. Physical unit families (duration, area, weight, temperature, distance, volume)
    for dim, dim_re, unit_res in _PHYSICAL_PATTERNS:
        if dim_re.search(text):
            matched_unit = None
            for u_name, u_re in unit_res:
                if u_re.search(text):
                    matched_unit = u_name
                    break
            return MetricUnitProfile(dimension=dim, unit=matched_unit, aggregation=agg)

    # 4. Currency totals / monetary aggregates
    if sem_type == "currency":
        return MetricUnitProfile(dimension="currency", unit=sem_curr, aggregation=agg if agg != "unknown" else "sum")

    # 5. Discrete counts / quantities
    if sem_type == "count":
        return MetricUnitProfile(dimension="count", unit="count", aggregation=agg if agg != "unknown" else "count")

    return MetricUnitProfile(dimension="unknown", unit=None, aggregation=agg)


def check_metric_compatibility(
    profile_a: MetricUnitProfile,
    profile_b: MetricUnitProfile,
) -> tuple[bool, str | None]:
    """Return (compatible, suppression_reason) for direct ratio/difference comparisons."""
    da, db = profile_a.dimension, profile_b.dimension

    if da == "unknown" or db == "unknown":
        return (
            False,
            "One or both metrics have unspecified units; direct comparison skipped to avoid invalid unit mixing.",
        )

    if da != db:
        pair = {da, db}
        if pair == {"currency", "unit_rate"}:
            return (
                False,
                "Currency totals cannot be directly compared as a ratio against unit rates or averages.",
            )
        if "percentage" in pair:
            return (
                False,
                "Percentages cannot be directly compared with absolute quantities.",
            )
        return (
            False,
            f"Incompatible metric dimensions ({da} vs {db}); direct comparison skipped without unit conversion.",
        )

    # Same dimensional family — verify specific unit / currency metadata
    if da == "currency":
        if not profile_a.unit or not profile_b.unit:
            return (
                False,
                "Missing currency metadata on one or both monetary metrics; direct comparison skipped.",
            )
        if profile_a.unit != profile_b.unit:
            return (
                False,
                f"Incompatible currencies ({profile_a.unit} vs {profile_b.unit}); direct comparison skipped.",
            )

    elif da not in {"count", "percentage"}:
        # Physical units or unit rates must share an explicit compatible unit scale
        if not profile_a.unit or not profile_b.unit or profile_a.unit != profile_b.unit:
            ua = profile_a.unit or "unspecified"
            ub = profile_b.unit or "unspecified"
            return (
                False,
                f"Incompatible {da} units ({ua} vs {ub}); direct comparison skipped without unit conversion.",
            )

    # Aggregation compatibility (never take a direct sum-vs-avg ratio)
    aa, ab = profile_a.aggregation, profile_b.aggregation
    if aa != "unknown" and ab != "unknown":
        if {aa, ab} == {"sum", "avg"} or {aa, ab} == {"count", "avg"}:
            return (
                False,
                f"Incompatible aggregations ({aa} vs {ab}); direct ratio comparison skipped.",
            )

    return True, None
