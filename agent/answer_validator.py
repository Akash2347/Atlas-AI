"""Deterministic claim-level evidence validation and hallucination prevention for Atlas AI.

Validates natural-language analytical answers and descriptions produced by Qwen
against executed SQL rows, columns, truncation metadata, and chart contracts
with zero extra LLM calls (< 2ms overhead).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import re
from typing import Any


_STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "for", "from", "with", "by",
    "and", "or", "is", "are", "was", "were", "be", "been", "being", "has", "have",
    "had", "this", "that", "these", "those", "it", "its", "their", "they", "them",
    "as", "than", "more", "most", "less", "least", "very", "much", "many", "some",
    "any", "all", "no", "not", "into", "over", "under", "between", "during", "across",
    "higher", "lower", "greater", "smaller", "larger", "increase", "increased",
    "decrease", "decreased", "growth", "decline", "change", "changed", "total",
    "average", "count", "rate", "value", "amount", "number", "percent", "percentage",
    "crore", "lakh", "million", "billion", "thousand", "inr", "usd", "eur", "gbp",
    "row", "rows", "record", "records", "result", "results", "data", "dataset",
    "booking", "bookings", "sale", "sales", "project", "projects", "city", "cities",
    "year", "month", "quarter", "period", "only", "which", "while", "where", "when",
})

_CAUSAL_CONNECTOR_RE = re.compile(
    r"\b(?:because(?:\s+of)?|due\s+to|driven\s+by|caused\s+by|attributed\s+to|"
    r"as\s+a\s+result\s+of|stemming\s+from|owing\s+to|thanks\s+to|fueled\s+by|"
    r"reflects\s+(?:stronger|weaker|better|worse|improved|declining)|"
    r"indicates\s+(?:stronger|weaker|better|worse|improved|declining)|"
    r"drove\s+(?:higher|lower|stronger|weaker|the))\b",
    re.I,
)

_RECOMMENDATION_RE = re.compile(
    r"\b(?:you\s+should|we\s+recommend|i\s+recommend|recommend\s+(?:that|investing|cutting|"
    r"launching|increasing|reducing|focusing|allocating|adjusting|offering)|"
    r"should\s+(?:immediately|consider|increase|reduce|cut|launch|allocate|focus|prioritize)|"
    r"must\s+(?:prioritize|increase|reduce|cut|allocate)|actionable\s+next\s+step)\b",
    re.I,
)

_TOP_CLAIM_RE = re.compile(
    r"\b(?:is\s+the\s+(?:highest|top|largest|biggest|leading|#1)|"
    r"has\s+the\s+(?:highest|largest|most)|"
    r"leads?\s+(?:all|the|with|in|by)|"
    r"ranks?\s+(?:first|#1|highest|top))\b",
    re.I,
)

_BOTTOM_CLAIM_RE = re.compile(
    r"\b(?:is\s+the\s+(?:lowest|smallest|bottom|least)|"
    r"has\s+the\s+(?:lowest|smallest|fewest|least)|"
    r"ranks?\s+(?:last|lowest|bottom))\b",
    re.I,
)

_SAMPLE_DISCLOSURE_RE = re.compile(
    r"\b(?:sample|sampled|subset|partial|truncated|first\s+\d+|top\s+\d+\s+rows|"
    r"shown\s+rows|returned\s+\d+\s+of\s+\d+|\d+\s+of\s+[\d,]+\s+(?:total\s+)?rows)\b",
    re.I,
)

_DATASET_WIDE_OVERCLAIM_RE = re.compile(
    r"\b(?:across\s+the\s+entire\s+dataset|complete\s+dataset|overall\s+(?:highest|lowest|top)|"
    r"complete\s+ranking|across\s+all\s+(?:bookings|records|rows|projects|cities))\b",
    re.I,
)

_WHY_QUESTION_RE = re.compile(
    r"\b(?:why\b|what\s+caused|reason(?:s)?\s+(?:for|behind)|explain\s+why|root\s+cause)\b",
    re.I,
)

_NULL_DISCLOSURE_RE = re.compile(
    r"\b(?:null|missing|no\s+(?:available\s+|non-null\s+|matching\s+)?(?:data|values?|records?|rows?)|"
    r"not\s+available|unavailable|empty|none\s+recorded)\b",
    re.I,
)


@dataclass
class AnswerValidationReport:
    issues: list[str] = field(default_factory=list)
    hard_fallback: bool = False
    sanitized_answer: str = ""
    sanitized_description: str = ""
    extra_limitations: list[str] = field(default_factory=list)
    unsupported_claims: list[dict[str, str]] = field(default_factory=list)
    causal_hallucinations: list[str] = field(default_factory=list)
    ranking_ok: bool = True
    incomplete_disclosure_ok: bool = True
    chart_consistent: bool = True


def _tokens(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z]{3,}", str(text or "").casefold())
        if w not in _STOPWORDS
    }


def _to_dec(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    if isinstance(val, (int, float)):
        try:
            d = Decimal(str(val))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(val, str):
        try:
            d = Decimal(val.strip())
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def _evidence_vocabulary(
    rows: list[dict],
    columns: list[str],
    sql: str = "",
    knowledge_context: dict | None = None,
) -> set[str]:
    vocab: set[str] = set()
    for col in columns:
        vocab |= _tokens(str(col).replace("_", " "))
    if sql:
        vocab |= _tokens(sql.replace("_", " "))
    for row in rows[:30]:
        if not isinstance(row, dict):
            continue
        for val in row.values():
            if isinstance(val, str) and len(val) <= 120:
                vocab |= _tokens(val.replace("_", " "))
    if isinstance(knowledge_context, dict):
        vocab |= _tokens(str(knowledge_context)[:2000])
    return vocab


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", str(text or "").strip())
    return [p.strip() for p in parts if p.strip()]


def _check_causal_and_recommendations(
    text: str,
    evidence_vocab: set[str],
    *,
    is_answer: bool,
) -> tuple[str, list[dict[str, str]], list[str]]:
    """Strip unsupported causal explanations and prescriptive recommendations."""
    kept: list[str] = []
    unsupported: list[dict[str, str]] = []
    causal_hits: list[str] = []

    for sent in _split_sentences(text):
        # 1. Prescriptive recommendations in factual answer
        if is_answer and _RECOMMENDATION_RE.search(sent):
            unsupported.append({
                "category": "unsupported_recommendation",
                "excerpt": sent[:180],
                "reason": "Prescriptive recommendation is not an executed analytical finding.",
            })
            continue

        # 2. Unsupported causal / invented explanation
        m = _CAUSAL_CONNECTOR_RE.search(sent)
        if m:
            cause_clause = sent[m.end():]
            cause_tokens = _tokens(cause_clause)
            ungrounded = [t for t in cause_tokens if t not in evidence_vocab]
            # If the explanatory clause introduces >= 2 non-evidence domain nouns,
            # or >= 1 non-evidence noun when the clause has no evidence tokens at all,
            # treat it as an unsupported causal explanation.
            grounded = [t for t in cause_tokens if t in evidence_vocab]
            if len(ungrounded) >= 2 or (len(ungrounded) >= 1 and not grounded):
                causal_hits.append(sent[:180])
                unsupported.append({
                    "category": "unsupported_causal_claim",
                    "excerpt": sent[:180],
                    "reason": f"Causal explanation references concepts not present in executed results: {', '.join(sorted(ungrounded)[:5])}",
                })
                # Keep the factual prefix before the causal connector only if it is grounded in evidence.
                prefix = sent[:m.start()].rstrip(" ,;:-")
                prefix_tokens = _tokens(prefix)
                prefix_ungrounded = [t for t in prefix_tokens if t not in evidence_vocab]
                if len(prefix.split()) >= 3 and len(prefix_ungrounded) == 0:
                    kept.append(prefix + ".")
                continue

        kept.append(sent)

    return " ".join(kept).strip(), unsupported, causal_hits


def _verify_ranking_fidelity(answer: str, rows: list[dict], columns: list[str]) -> tuple[bool, str | None]:
    """Verify top/bottom superlative entity claims against actual returned rows."""
    if len(rows) < 2 or not answer.strip():
        return True, None

    numeric_cols = [
        c for c in columns
        if any(_to_dec(r.get(c)) is not None for r in rows if isinstance(r, dict))
    ]
    dim_cols = [
        c for c in columns
        if c not in numeric_cols and any(isinstance(r.get(c), str) and r.get(c).strip() for r in rows if isinstance(r, dict))
    ]
    if not numeric_cols or not dim_cols:
        return True, None

    dim_col = dim_cols[0]
    top_entities: set[str] = set()
    bottom_entities: set[str] = set()
    all_entities: list[str] = []

    for r in rows:
        if isinstance(r, dict) and isinstance(r.get(dim_col), str) and r.get(dim_col).strip():
            all_entities.append(r[dim_col].strip())

    for nc in numeric_cols:
        scored = [
            (str(r.get(dim_col)).strip().casefold(), dec)
            for r in rows
            if isinstance(r, dict) and r.get(dim_col) is not None and (dec := _to_dec(r.get(nc))) is not None
        ]
        if not scored:
            continue
        max_val = max(v for _, v in scored)
        min_val = min(v for _, v in scored)
        for ent, v in scored:
            if v == max_val:
                top_entities.add(ent)
            if v == min_val:
                bottom_entities.add(ent)

    for sent in _split_sentences(answer):
        sent_cf = sent.casefold()
        has_top = bool(_TOP_CLAIM_RE.search(sent))
        has_bot = bool(_BOTTOM_CLAIM_RE.search(sent))
        if not (has_top or has_bot):
            continue
        # Only check sentences that mention a single entity clearly as the subject of the superlative.
        mentioned = [e for e in dict.fromkeys(all_entities) if len(e) >= 3 and e.casefold() in sent_cf]
        if len(mentioned) == 1:
            ent_cf = mentioned[0].casefold()
            if has_top and not has_bot and ent_cf not in top_entities:
                return False, f"Claimed '{mentioned[0]}' is highest/top, but it does not hold the maximum value in returned rows."
            if has_bot and not has_top and ent_cf not in bottom_entities:
                return False, f"Claimed '{mentioned[0]}' is lowest/bottom, but it does not hold the minimum value in returned rows."
    return True, None


def validate_answer_claims(
    answer: str,
    description: str,
    question: str,
    rows: list[dict],
    result: dict[str, Any],
    *,
    sql: str = "",
    is_sampled: bool = False,
    total_rows: int | None = None,
    sampled_rows: int | None = None,
    visualization: dict[str, Any] | None = None,
    knowledge_context: dict | None = None,
) -> AnswerValidationReport:
    """Run deterministic claim-level validation on Qwen's answer & description."""
    report = AnswerValidationReport(
        sanitized_answer=(answer or "").strip(),
        sanitized_description=(description or "").strip(),
    )
    columns = list(result.get("columns") or (list(rows[0]) if rows and isinstance(rows[0], dict) else []))

    # 1. Empty result honesty
    if not rows:
        if report.sanitized_answer and not _NULL_DISCLOSURE_RE.search(report.sanitized_answer):
            report.issues.append("empty_result_fabrication")
            report.hard_fallback = True
            report.unsupported_claims.append({
                "category": "empty_result_fabrication",
                "excerpt": report.sanitized_answer[:180],
                "reason": "Query returned 0 rows, but answer did not state that no matching records were found.",
            })
        return report

    # 2. All-NULL single-row scalar result (NULL vs zero)
    if len(rows) == 1 and isinstance(rows[0], dict):
        non_null_vals = [v for v in rows[0].values() if v is not None]
        if not non_null_vals:
            if not _NULL_DISCLOSURE_RE.search(report.sanitized_answer):
                report.issues.append("null_as_zero_misrepresentation")
                report.sanitized_answer = (
                    "The query returned NULL (no non-null values were available for this metric), "
                    "so a numeric value cannot be computed rather than assuming zero."
                )
                report.unsupported_claims.append({
                    "category": "null_as_zero_misrepresentation",
                    "excerpt": (answer or "")[:180],
                    "reason": "Executed SQL returned NULL; missing data must not be reported as 0.",
                })
                return report

    # 3. Ranking fidelity check
    ranking_ok, rank_reason = _verify_ranking_fidelity(report.sanitized_answer, rows, columns)
    if not ranking_ok:
        report.ranking_ok = False
        report.issues.append("ranking_contradiction")
        report.hard_fallback = True
        report.unsupported_claims.append({
            "category": "ranking_contradiction",
            "excerpt": report.sanitized_answer[:180],
            "reason": rank_reason or "Entity ranking contradicts executed rows.",
        })

    # 4. Causal & recommendation hallucination check
    vocab = _evidence_vocabulary(rows, columns, sql=sql, knowledge_context=knowledge_context)
    clean_ans, ans_unsup, ans_causal = _check_causal_and_recommendations(
        report.sanitized_answer, vocab, is_answer=True
    )
    clean_desc, desc_unsup, desc_causal = _check_causal_and_recommendations(
        report.sanitized_description, vocab, is_answer=False
    )
    if ans_unsup or desc_unsup:
        report.unsupported_claims.extend(ans_unsup + desc_unsup)
        report.causal_hallucinations.extend(ans_causal + desc_causal)
        if ans_causal or desc_causal:
            report.issues.append("unsupported_causal_claim")
        if any(u["category"] == "unsupported_recommendation" for u in ans_unsup):
            report.issues.append("unsupported_recommendation")
        if clean_ans:
            if _WHY_QUESTION_RE.search(question) and (ans_causal or desc_causal) and "do not establish" not in clean_ans.casefold():
                clean_ans = clean_ans.rstrip() + " The available results do not establish the underlying cause."
            report.sanitized_answer = clean_ans
        else:
            report.hard_fallback = True
        report.sanitized_description = clean_desc

    # 5. Incomplete / sampled / truncated result disclosure
    if is_sampled:
        t_rows = total_rows if total_rows is not None else len(rows)
        s_rows = sampled_rows if sampled_rows is not None else len(rows)
        combined = f"{report.sanitized_answer} {report.sanitized_description}"
        has_disclosure = bool(_SAMPLE_DISCLOSURE_RE.search(combined))
        has_overclaim = bool(_DATASET_WIDE_OVERCLAIM_RE.search(report.sanitized_answer))
        if has_overclaim or not has_disclosure:
            report.incomplete_disclosure_ok = False
            report.issues.append("missing_sample_disclosure")
            note = (
                f"Note: Based on a partial sample of {s_rows:,} of {t_rows:,} returned rows; "
                "figures and rankings may not reflect the complete dataset."
            )
            report.extra_limitations.append(note)
            if has_overclaim:
                report.sanitized_answer = _DATASET_WIDE_OVERCLAIM_RE.sub("within the displayed sample", report.sanitized_answer)
            if report.sanitized_description:
                report.sanitized_description = f"{report.sanitized_description} {note}".strip()
            else:
                report.sanitized_description = note

    # 6. Chart-to-answer consistency
    if isinstance(visualization, dict) and visualization.get("recommended"):
        v_field = visualization.get("value_field") or visualization.get("y_axis")
        c_field = visualization.get("category_field") or visualization.get("x_axis")
        series = visualization.get("series") or []
        if len(rows) < 2 or (v_field and v_field not in columns) or (c_field and c_field not in columns) or any(s not in columns for s in series):
            report.chart_consistent = False
            report.issues.append("chart_answer_contradiction")

    return report
