"""Deterministic-first strict intent classification for Atlas BI Dashboards.

Design guarantees:
- Zero LLM calls for ordinary analytical questions, single chart/table requests,
  and general discussion about dashboards.
- Dashboard generation runs ONLY when the user explicitly requests a dashboard.
- Dashboard follow-ups (modify, refresh, retrieve, explain) operate on the
  conversation's active dashboard when one exists, without turning ordinary
  analytical questions into dashboard operations.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Literal

DashboardIntentType = Literal[
    "dashboard_create",
    "dashboard_modify",
    "dashboard_refresh",
    "dashboard_retrieve",
    "dashboard_explain",
    "dashboard_analysis",
    "dashboard_discussion",
    "ordinary_chart_or_table",
    "ordinary_analysis",
]

_DASHBOARD_NOUN = re.compile(r"\bdashboards?\b", re.I)

# General educational / conceptual / definitional questions strictly ABOUT the concept of BI dashboards.
# Never match analytical questions like "What are the top contributors in <X> Dashboard?".
_DISCUSSION_PATTERNS = (
    re.compile(
        r"^\s*(?:what\s+(?:is|are)\s+(?:a\s+|an\s+|the\s+)?(?:bi\s+|business\s+intelligence\s+|analytics?\s+)?dashboards?"
        r"(?:\s+(?:used\s+for|good\s+for|in\s+bi|for))?\s*[.?!]*$|"
        r"(?:define|meaning\s+of)\s+(?:a\s+|an\s+)?(?:bi\s+)?dashboards?\b|"
        r"explain\s+(?:what\s+(?:a\s+|an\s+)?(?:bi\s+)?dashboards?\s+(?:is|are)|how\s+(?:a\s+|an\s+|bi\s+)?dashboards?\s+work)|"
        r"how\s+(?:do|does|should|can)\s+(?:a\s+|an\s+|bi\s+)?dashboards?\s+(?:work|help|be\s+used)\b)",
        re.I,
    ),
    re.compile(
        r"^\s*(?:tell\s+me\s+about|describe|pros\s+and\s+cons\s+of|best\s+practices\s+for)\s+(?:a\s+|an\s+|bi\s+)?dashboards?\s*[.?!]*$",
        re.I,
    ),
    re.compile(
        r"^\s*(?:compare|difference\s+between)\s+(?:a\s+|an\s+)?(?:bi\s+)?dashboards?\s+(?:and|vs\.?|versus)\s+(?:a\s+|an\s+)?(?:reports?|charts?|tables?)\b",
        re.I,
    ),
    re.compile(r"\bhow\s+(?:bi\s+)?dashboards?\s+work\b", re.I),
    re.compile(r"\bwhat\s+makes\s+(?:a\s+)?good\s+(?:bi\s+)?dashboard\b", re.I),
    re.compile(r"\bdashboard\s+vs\.?\s+(?:report|chart|table)\b", re.I),
)

# Analytical data questions that reference an existing dashboard (e.g. "What are the top contributors in <Dashboard>?").
_DASHBOARD_ANALYTICAL_QUERY = re.compile(
    r"\b(?:top|bottom|highest|lowest|largest|smallest|most|least|best|worst|contributors?|leaders?|"
    r"breakdown|break\s+down|distribution|share|percentage|percent|total|sum|average|avg|count|how\s+many|how\s+much|"
    r"compare|comparison|versus|vs\.?|rank|ranking|trend|over\s+time|by\s+\w+|which\s+\w+|what\s+(?:are|is)\s+the\s+(?:top|main|key|total|highest|lowest|largest|biggest))\b",
    re.I,
)

# Extracts a named dashboard reference like "in Real Estate Sales & Cancellations Dashboard (USD)".
_NAMED_DASHBOARD_REF = re.compile(
    r"\b(?:in|from|on|of|for|about|within)\s+(?:the\s+|my\s+)?([A-Za-z0-9][A-Za-z0-9\s&/,\-()]{1,100}?\bdashboards?(?:\s*\([A-Za-z0-9\s\-]{1,16}\))?)",
    re.I,
)

# Explicit verbs / frames indicating dashboard creation.
_CREATE_VERBS = (
    r"(?:build|create|generate|make|design|produce|construct|prepare|assemble|"
    r"put\s+together|spin\s+up|craft|provide|give|show|display|render|set\s+up|need|want|would\s+like)"
)
_CREATE_DASHBOARD_PATTERNS = (
    # "build a dashboard", "create a sales dashboard", "generate an executive dashboard"
    re.compile(rf"\b{_CREATE_VERBS}\b(?:\s+(?:me|us))?(?:\s+with)?\s+(?:a|an|the|new|another|my|this)?\s*(?:[\w\-/]+\s+){{0,5}}dashboards?\b", re.I),
    # "dashboard for this database", "sales dashboard showing monthly revenue" (imperative/fragment request)
    re.compile(r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:a\s+|an\s+|new\s+)?(?:[\w\-/]+\s+){0,4}dashboards?\s+(?:for|of|about|showing|with|tracking|covering|on|analyzing|monitoring)\b", re.I),
    # "turn this into a dashboard", "convert this to a dashboard"
    re.compile(r"\b(?:turn|convert|transform)\b.*\binto\s+(?:a\s+|an\s+)?(?:[\w\-/]+\s+){0,3}dashboards?\b", re.I),
)

# Explicit request for a *new* / *another* dashboard even if one already exists in the chat.
_EXPLICIT_NEW_DASHBOARD = re.compile(
    r"\b(?:new|another|separate|second|fresh|different)\s+(?:[\w\-/]+\s+){0,4}dashboards?\b",
    re.I,
)

# Refresh existing dashboard.
_REFRESH_PATTERNS = (
    re.compile(r"\b(?:refresh|reload|re-?run|re-?fetch|sync|update)\b(?:\s+(?:the|this|my|current|all))?\s*(?:[\w\-/]+\s+){0,2}dashboards?\b", re.I),
    re.compile(r"^\s*(?:refresh|reload|re-?run)\s+(?:it|this|everything|all\s+widgets|the\s+widgets)\s*[.!?]*$", re.I),
    re.compile(r"\b(?:refresh|reload)\s+(?:the\s+|this\s+)?(?:kpi|chart|widget|table|metrics?)\b", re.I),
)

# Retrieve / reopen existing dashboard.
_RETRIEVE_PATTERNS = (
    re.compile(r"\b(?:re-?open|bring\s+back|open|show|display|view|load|pull\s+up|get)\b(?:\s+(?:me|us))?\s+(?:the|this|that|my|last|previous|existing|saved)\s+(?:[\w\-/]+\s+){0,3}dashboards?(?:\s+again)?\b", re.I),
    re.compile(r"\bshow\s+(?:the\s+|this\s+|that\s+|my\s+)?dashboards?\s+again\b", re.I),
    re.compile(r"\bback\s+to\s+(?:the\s+|my\s+)?dashboard\b", re.I),
)

# Explicit reference to modifying the dashboard (even without active_dashboard, mentions "dashboard" + edit verb).
_EXPLICIT_DASHBOARD_MODIFY = re.compile(
    r"\b(?:add|include|append|insert|put|remove|delete|drop|hide|change|switch|convert|update|edit|modify|rename|resize|move|reorder|filter)\b"
    r".*\b(?:to|on|in|from|of)\s+(?:the\s+|this\s+|that\s+|my\s+)?dashboards?\b",
    re.I,
)
_DASHBOARD_MODIFY_TARGET = re.compile(
    r"\b(?:modify|edit|update|customize|adjust|filter)\s+(?:the\s+|this\s+|that\s+|my\s+)?dashboards?\b",
    re.I,
)

# Contextual follow-up modifications when a dashboard is ALREADY active in this conversation.
_FOLLOWUP_ADD_WIDGET = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+|also\s+|now\s+)?(?:add|include|insert|append)\s+"
    r"(?:a|an|another|one\s+more)?\s*(?:[\w\-/]+\s+){0,5}"
    r"(?:chart|graph|plot|kpi|card|metric|widget|table|trend|breakdown|comparison|filter|slicer|date\s+filter|period\s+comparison)\b",
    re.I,
)
_FOLLOWUP_REMOVE_WIDGET = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:remove|delete|drop|hide|get\s+rid\s+of)\s+"
    r"(?:the|this|that)?\s*(?:[\w\-/]+\s+){0,5}(?:kpi|card|chart|graph|widget|table|filter)\b",
    re.I,
)
_FOLLOWUP_CHANGE_CHART = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:change|switch|convert|turn|make)\s+"
    r"(?:the|this|that)\s+(?:[\w\-/]+\s+){0,5}(?:chart|graph|plot|widget|visual(?:ization)?)\s+"
    r"(?:to|into)\s+(?:a\s+|an\s+)?(?:[\w\-\s]+)",
    re.I,
)
_FOLLOWUP_FILTER_DASHBOARD = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:add\s+(?:a\s+|an\s+)?(?:[\w\-/]+\s+){0,2}filter|"
    r"filter\s+(?:the\s+|this\s+)?dashboard|"
    r"filter\s+(?:all\s+)?widgets|"
    r"apply\s+(?:a\s+)?(?:date|global|dashboard)\s+filter|"
    r"set\s+(?:the\s+)?date\s+range\s+(?:to|from))\b",
    re.I,
)
_FOLLOWUP_COMPARISON = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:add|include)\s+(?:a\s+)?comparison\s+with\s+(?:the\s+)?(?:previous|prior|last)\b",
    re.I,
)
_FOLLOWUP_CHANGE_CURRENCY = re.compile(
    r"(?:^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:show|display|convert|switch(?:\s+back)?|change|set|use|render|format)\b"
    r"(?:.*\b(?:financial|values?|metrics?|amounts?|revenue|sales|profit|numbers?|currency|dashboard|everything|all)\b|\s+(?:back\s+)?to\b))",
    re.I,
)

# Contextual explanation / analytical insights referring to an existing dashboard or its widgets.
_FOLLOWUP_EXPLAIN_DASHBOARD = re.compile(
    r"(?:\b(?:explain|why|what\s+explains|what\s+caused|summarize|interpret|walk\s+me\s+through|describe|analyze|"
    r"what\s+(?:are|is)\s+(?:the\s+)?(?:key|main|important|top|notable)|what\s+does)\b"
    r".*\b(?:this\s+chart|that\s+chart|this\s+kpi|that\s+kpi|this\s+widget|that\s+widget|this\s+metric|that\s+metric|"
    r"this\s+dashboard|the\s+dashboard|the\s+(?:[\w\-/]+\s+){0,4}(?:trend|chart|kpi|widget|metric)|"
    r"the\s+spike|this\s+spike|unusual\s+spike|"
    r"that\s+happen(?:ed)?|it\s+(?:drop|decline|increase|spike))\b|"
    r"^\s*(?:summarize|explain|interpret|describe)\s+(?:this|the|that)\s+(?:[\w\-/]+\s+){0,4}(?:dashboard|chart|kpi|trend|widget|metric)\b|"
    r"^\s*why\s+did\s+(?:that|this|it)\s+(?:happen|drop|decline|increase|spike|change)\b)",
    re.I,
)

# Insight/comparison question that may be answerable directly from an active dashboard's widgets.
_WIDGET_INSIGHT_QUESTION = re.compile(
    r"(?:\b(?:which|what)\b.*\b(?:performed\s+best|performed\s+worst|highest|lowest|top|bottom|contributes?\s+(?:the\s+)?most|"
    r"leads?|largest\s+share|trend\s+indicate|insights?)\b|"
    r"\bcompare\s+(?:the\s+)?(?:highest|lowest|top|bottom)\b|"
    r"\bcompare\s+\S+.*\b(?:and|vs\.?|versus|with|to)\b|"
    r"\b(?:explain|why)\b.*\b(?:trend|spike|decline|declining|drop|dropping|increase|increasing|decrease|decreasing|fluctuation|outlier)\b)",
    re.I,
)

# Ordinary single chart or table request (must NOT trigger dashboard generation).
_ORDINARY_CHART_OR_TABLE = re.compile(
    r"(?:\b(?:show|give|plot|draw|create|make|generate|display|render|build)\b"
    r"(?:\s+(?:me|us))?\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:[\w\-/]+\s+){0,4}"
    r"(?:chart|graph|plot|histogram|table|pivot\s+table|spreadsheet)\b|"
    r"\b(?:as|in)\s+(?:a\s+|an\s+)?(?:(?:bar|line|area|pie|donut|doughnut|scatter|stacked|grouped|horizontal|pivot)\s+){0,2}"
    r"(?:chart|graph|plot|table)\b)",
    re.I,
)

_CHART_TYPE_EXTRACTOR = re.compile(
    r"\b(horizontal\s+bar|grouped\s+bar|stacked\s+bar|stacked\s+area|multi[- ]?line|"
    r"bar|line|area|pie|doughnut|donut|scatter)\s*(?:chart|graph|plot)?\b",
    re.I,
)


def _normalize_chart_type(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(r"[\s\-]+", "_", raw.strip().lower())
    mapping = {
        "donut": "doughnut",
        "multiline": "multi_line",
    }
    return mapping.get(cleaned, cleaned)


def _extract_chart_type(text: str) -> str | None:
    match = _CHART_TYPE_EXTRACTOR.search(text)
    return _normalize_chart_type(match.group(1)) if match else None


def find_active_dashboard_in_history(history: list[dict] | None) -> dict[str, Any] | None:
    """Return metadata of the most recent dashboard present in conversation history."""
    if not history:
        return None
    for message in reversed(history):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        result = message.get("result")
        if not isinstance(result, dict):
            continue
        dash = result.get("dashboard")
        if isinstance(dash, dict) and dash.get("dashboard_id"):
            return {
                "dashboard_id": str(dash["dashboard_id"]),
                "title": dash.get("title"),
                "version": dash.get("version"),
                "source_ids": dash.get("source_ids") or [],
                "widgets": [
                    {
                        "id": w.get("id"),
                        "title": w.get("title"),
                        "widget_type": w.get("widget_type"),
                        "columns": w.get("columns") or [],
                    }
                    for w in (dash.get("widgets") or [])
                    if isinstance(w, dict)
                ],
            }
    return None


def _last_turn_was_dashboard_context(history: list[dict] | None) -> bool:
    """True when the most recent assistant message was either a dashboard or a dashboard explanation."""
    if not history:
        return False
    for message in reversed(history):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        result = message.get("result")
        if not isinstance(result, dict):
            return False
        if isinstance(result.get("dashboard"), dict) and result["dashboard"].get("dashboard_id"):
            return True
        ctx = result.get("analysis_context")
        if isinstance(ctx, dict) and ctx.get("dashboard_id"):
            return True
        return False
    return False


def _question_overlaps_dashboard_widgets(text: str, dash_ctx: dict[str, Any] | None) -> bool:
    """Check whether question tokens dynamically reference any active dashboard widget's title or columns."""
    if not isinstance(dash_ctx, dict):
        return False
    stop = {"the", "this", "that", "what", "which", "why", "how", "did", "does", "was", "were", "are", "from", "with", "most", "best", "worst", "high", "highest", "low", "lowest", "compare", "explain", "trend", "chart", "metric", "dashboard", "sales", "value"}
    q_tokens = {t for t in re.findall(r"[a-zA-Z0-9]+", text.casefold()) if len(t) >= 3}
    if not q_tokens:
        return False
    widget_tokens: set[str] = set()
    for w in (dash_ctx.get("widgets") or []):
        if not isinstance(w, dict):
            continue
        blob = " ".join([
            str(w.get("title") or ""),
            " ".join(str(c) for c in (w.get("columns") or [])),
            str(w.get("question") or ""),
        ]).casefold()
        widget_tokens.update(t for t in re.findall(r"[a-zA-Z0-9]+", blob) if len(t) >= 3)
    if not widget_tokens:
        return False
    # Check meaningful overlap (including singular/plural stems like project/projects, booking/bookings)
    q_stems = {t.rstrip("s") for t in q_tokens if t not in {"the", "this", "that", "what", "which", "why", "how", "from", "with", "and", "for"}}
    w_stems = {t.rstrip("s") for t in widget_tokens}
    overlap = q_stems & w_stems
    if overlap - stop:
        return True
    # Also allow exact stem matches on metric nouns like 'sale'/'revenue' when widgets actually have them
    return bool(overlap & {"sale", "revenue", "profit", "booking", "cost", "order", "ticket", "margin"})


def _title_tokens(text: str) -> set[str]:
    stop = {"the", "a", "an", "my", "this", "that", "dashboard", "dashboards", "bi", "in", "of", "for", "on", "and", "usd", "inr", "eur", "gbp", "aed"}
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").casefold()) if len(t) >= 2 and t not in stop}


def resolve_referenced_dashboard(
    question: str,
    available_dashboards: list[dict[str, Any]] | None = None,
    active_dashboard: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Dynamically match a dashboard referenced by name in the user's question.

    Returns (matched_dashboard, unresolved_reference_name). Never hardcodes dashboard names.
    """
    text = (question or "").strip()
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in [active_dashboard, *(available_dashboards or [])]:
        if isinstance(item, dict) and item.get("dashboard_id"):
            did = str(item["dashboard_id"])
            if did not in seen_ids:
                seen_ids.add(did)
                candidates.append(item)

    if not text:
        return None, None

    q_norm = re.sub(r"\s+", " ", text.casefold())
    best: dict[str, Any] | None = None
    best_score = 0.0

    for cand in candidates:
        title = str(cand.get("title") or "").strip()
        if not title:
            continue
        t_norm = re.sub(r"\s+", " ", title.casefold())
        # Exact (case-insensitive) title containment (ignoring optional currency suffix like "(USD)")
        t_base = re.sub(r"\s*\([a-z]{3}\)\s*$", "", t_norm).strip()
        if t_norm in q_norm or (len(t_base) >= 5 and t_base in q_norm):
            score = 1.0 + len(t_base) / 200.0
            if score > best_score:
                best_score = score
                best = cand
            continue
        t_toks = _title_tokens(title)
        q_toks = _title_tokens(text)
        if t_toks and q_toks:
            overlap = t_toks & q_toks
            coverage = len(overlap) / len(t_toks)
            if len(overlap) >= 2 and coverage >= 0.6:
                if coverage > best_score:
                    best_score = coverage
                    best = cand

    if best is not None:
        return best, None

    # Check if the user explicitly named a specific dashboard that does not match any stored dashboard
    named_match = _NAMED_DASHBOARD_REF.search(text)
    if named_match:
        ref = named_match.group(1).strip(" ?.!,'\"")
        if _title_tokens(ref):
            return None, ref
    return None, None


@dataclass(frozen=True)
class DashboardIntentResult:
    intent: DashboardIntentType
    confidence: float
    reason: str
    target_dashboard_id: str | None = None
    target_dashboard_title: str | None = None
    unresolved_dashboard_reference: str | None = None
    modification_action: str | None = None
    requested_chart_type: str | None = None
    requested_currency: str | None = None
    requested_rate_date: str | None = None

    @property
    def requires_dashboard_pipeline(self) -> bool:
        return self.intent in {
            "dashboard_create",
            "dashboard_modify",
            "dashboard_refresh",
            "dashboard_retrieve",
            "dashboard_explain",
        }


def classify_dashboard_intent(
    question: str,
    history: list[dict] | None = None,
    *,
    active_dashboard: dict[str, Any] | None = None,
    available_dashboards: list[dict[str, Any]] | None = None,
) -> DashboardIntentResult:
    """Strictly classify whether a user message targets the BI dashboard workflow.

    Never invokes an LLM. Ordinary analytical questions, analytical questions about
    an existing dashboard, single chart/table requests, and general discussion about
    dashboards are cleanly distinguished so analytical questions never enter generic
    conversational fallbacks.
    """
    text = (question or "").strip()
    if not text:
        return DashboardIntentResult(
            intent="ordinary_analysis",
            confidence=1.0,
            reason="empty_input",
        )

    history_dash = find_active_dashboard_in_history(history)
    matched_dash, unresolved_ref = resolve_referenced_dashboard(
        text, available_dashboards=available_dashboards, active_dashboard=active_dashboard or history_dash
    )
    dash_ctx = matched_dash or active_dashboard or history_dash
    active_id = str(dash_ctx["dashboard_id"]) if isinstance(dash_ctx, dict) and dash_ctx.get("dashboard_id") else None
    active_title = str(dash_ctx.get("title") or "") if isinstance(dash_ctx, dict) else None
    mentions_dashboard = bool(_DASHBOARD_NOUN.search(text))

    # 1. General discussion / conceptual questions strictly ABOUT dashboards must NEVER create one.
    if mentions_dashboard and any(pat.search(text) for pat in _DISCUSSION_PATTERNS):
        if active_id and _FOLLOWUP_EXPLAIN_DASHBOARD.search(text):
            return DashboardIntentResult(
                intent="dashboard_explain",
                confidence=0.92,
                reason="explain_active_dashboard",
                target_dashboard_id=active_id,
                target_dashboard_title=active_title,
            )
        return DashboardIntentResult(
            intent="dashboard_discussion",
            confidence=0.96,
            reason="conceptual_dashboard_discussion",
        )

    # 2. Explicit or contextual request to explain/analyze the active dashboard or its widgets
    # (when referring to "this/the dashboard" rather than querying a separately named dashboard).
    if active_id and matched_dash is None and _FOLLOWUP_EXPLAIN_DASHBOARD.search(text):
        return DashboardIntentResult(
            intent="dashboard_explain",
            confidence=0.93,
            reason="explain_active_dashboard_widget",
            target_dashboard_id=active_id,
            target_dashboard_title=active_title,
        )

    # 2b. Analytical data question referencing a named or active dashboard -> route to verified SQL analysis with dashboard context!
    if mentions_dashboard and _DASHBOARD_ANALYTICAL_QUERY.search(text) and not any(pat.search(text) for pat in _CREATE_DASHBOARD_PATTERNS):
        from web_api.currency import _extract_currency_from_text
        paren_curr_match = re.search(r"\((INR|USD|EUR|GBP|AED|JPY|CAD|AUD|SGD|CHF)\)", text, re.I)
        req_curr = _extract_currency_from_text(text) or (paren_curr_match.group(1).upper() if paren_curr_match else None)
        if matched_dash is not None:
            return DashboardIntentResult(
                intent="dashboard_analysis",
                confidence=0.95,
                reason="analytical_query_on_named_dashboard",
                target_dashboard_id=str(matched_dash["dashboard_id"]),
                target_dashboard_title=str(matched_dash.get("title") or ""),
                requested_currency=req_curr,
            )
        if unresolved_ref is not None:
            return DashboardIntentResult(
                intent="dashboard_analysis",
                confidence=0.90,
                reason="analytical_query_unresolved_dashboard_name",
                unresolved_dashboard_reference=unresolved_ref,
                requested_currency=req_curr,
            )
        if active_id:
            return DashboardIntentResult(
                intent="dashboard_analysis",
                confidence=0.92,
                reason="analytical_query_on_active_dashboard",
                target_dashboard_id=active_id,
                target_dashboard_title=active_title,
                requested_currency=req_curr,
            )
        return DashboardIntentResult(
            intent="ordinary_analysis",
            confidence=0.88,
            reason="analytical_query_mentioning_dashboard_without_target",
            requested_currency=req_curr,
        )

    if active_id and _FOLLOWUP_EXPLAIN_DASHBOARD.search(text):
        return DashboardIntentResult(
            intent="dashboard_explain",
            confidence=0.93,
            reason="explain_active_dashboard_widget",
            target_dashboard_id=active_id,
            target_dashboard_title=active_title,
        )
    if (
        active_id
        and not _ORDINARY_CHART_OR_TABLE.search(text)
        and _WIDGET_INSIGHT_QUESTION.search(text)
        and (_last_turn_was_dashboard_context(history) or _question_overlaps_dashboard_widgets(text, dash_ctx))
    ):
        return DashboardIntentResult(
            intent="dashboard_explain",
            confidence=0.90,
            reason="contextual_dashboard_insight_followup",
            target_dashboard_id=active_id,
        )

    # 3. Refresh existing dashboard.
    if active_id and any(pat.search(text) for pat in _REFRESH_PATTERNS):
        return DashboardIntentResult(
            intent="dashboard_refresh",
            confidence=0.95,
            reason="explicit_dashboard_refresh",
            target_dashboard_id=active_id,
        )
    if mentions_dashboard and _REFRESH_PATTERNS[0].search(text):
        return DashboardIntentResult(
            intent="dashboard_refresh",
            confidence=0.90,
            reason="explicit_dashboard_refresh_no_active",
            target_dashboard_id=active_id,
        )

    # 4. Retrieve / reopen existing dashboard (must precede generic "show ... dashboard").
    if active_id and any(pat.search(text) for pat in _RETRIEVE_PATTERNS):
        return DashboardIntentResult(
            intent="dashboard_retrieve",
            confidence=0.95,
            reason="explicit_dashboard_retrieve",
            target_dashboard_id=active_id,
        )
    if mentions_dashboard and re.search(r"\b(?:re-?open|show\s+(?:the\s+|my\s+)?dashboard\s+again|saved\s+dashboard|previous\s+dashboard)\b", text, re.I):
        return DashboardIntentResult(
            intent="dashboard_retrieve",
            confidence=0.90,
            reason="explicit_dashboard_retrieve_phrase",
            target_dashboard_id=active_id,
        )

    # 5. Explicit request to create a NEW / ANOTHER dashboard (even if one exists).
    if mentions_dashboard and _EXPLICIT_NEW_DASHBOARD.search(text):
        if any(pat.search(text) for pat in _CREATE_DASHBOARD_PATTERNS):
            return DashboardIntentResult(
                intent="dashboard_create",
                confidence=0.97,
                reason="explicit_new_dashboard_creation",
            )

    # 5b. Active dashboard display-currency change (never creates a duplicate dashboard!).
    if active_id and not _ORDINARY_CHART_OR_TABLE.search(text) and _FOLLOWUP_CHANGE_CURRENCY.search(text):
        from web_api.currency import _extract_currency_from_text, requested_rate_date
        req_curr = _extract_currency_from_text(text)
        if req_curr:
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.95,
                reason="followup_change_dashboard_currency",
                target_dashboard_id=active_id,
                modification_action="change_currency",
                requested_currency=req_curr,
                requested_rate_date=requested_rate_date(text),
            )

    # 6. Explicit dashboard modification (mentions dashboard + edit verb, or active dashboard follow-up).
    if mentions_dashboard and (_EXPLICIT_DASHBOARD_MODIFY.search(text) or _DASHBOARD_MODIFY_TARGET.search(text)):
        action = _infer_modification_action(text)
        return DashboardIntentResult(
            intent="dashboard_modify",
            confidence=0.94,
            reason="explicit_dashboard_modification",
            target_dashboard_id=active_id,
            modification_action=action,
            requested_chart_type=_extract_chart_type(text) if action == "change_chart_type" else None,
        )

    if active_id and not mentions_dashboard:
        if _FOLLOWUP_CHANGE_CHART.search(text):
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.93,
                reason="followup_change_widget_chart_type",
                target_dashboard_id=active_id,
                modification_action="change_chart_type",
                requested_chart_type=_extract_chart_type(text),
            )
        if _FOLLOWUP_REMOVE_WIDGET.search(text):
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.93,
                reason="followup_remove_widget",
                target_dashboard_id=active_id,
                modification_action="remove_widget",
            )
        if _FOLLOWUP_FILTER_DASHBOARD.search(text):
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.92,
                reason="followup_filter_dashboard",
                target_dashboard_id=active_id,
                modification_action="add_filter",
            )
        if _FOLLOWUP_COMPARISON.search(text):
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.91,
                reason="followup_add_comparison",
                target_dashboard_id=active_id,
                modification_action="add_comparison",
            )
        if _FOLLOWUP_ADD_WIDGET.search(text):
            return DashboardIntentResult(
                intent="dashboard_modify",
                confidence=0.92,
                reason="followup_add_widget",
                target_dashboard_id=active_id,
                modification_action="add_widget",
                requested_chart_type=_extract_chart_type(text),
            )

    # 7. Explicit dashboard creation.
    if mentions_dashboard and any(pat.search(text) for pat in _CREATE_DASHBOARD_PATTERNS):
        return DashboardIntentResult(
            intent="dashboard_create",
            confidence=0.96,
            reason="explicit_dashboard_creation",
        )

    # 8. Mentioning "dashboard" without an action verb (e.g., "I heard about dashboards") -> discussion/ordinary.
    if mentions_dashboard:
        return DashboardIntentResult(
            intent="dashboard_discussion",
            confidence=0.80,
            reason="non_actionable_dashboard_mention",
        )

    # 9. Ordinary single chart or table request (never triggers dashboard).
    if _ORDINARY_CHART_OR_TABLE.search(text):
        return DashboardIntentResult(
            intent="ordinary_chart_or_table",
            confidence=0.94,
            reason="single_chart_or_table_request",
            requested_chart_type=_extract_chart_type(text),
        )

    # 10. Default: ordinary analytical question.
    return DashboardIntentResult(
        intent="ordinary_analysis",
        confidence=0.95,
        reason="ordinary_analytical_question",
    )


def _infer_modification_action(text: str) -> str:
    lower = text.casefold()
    if re.search(r"\b(?:remove|delete|drop|hide)\b", lower):
        return "remove_widget"
    if re.search(r"\b(?:change|switch|convert|turn)\b.*\b(?:to|into)\b.*\b(?:bar|line|area|pie|donut|doughnut|scatter|chart)\b", lower):
        return "change_chart_type"
    if re.search(r"\b(?:filter|slicer|date\s+range)\b", lower):
        return "add_filter"
    if re.search(r"\bcomparison\b|\bprevious\s+period\b|\bprior\s+period\b|\byoy\b|\bmom\b", lower):
        return "add_comparison"
    if re.search(r"\b(?:add|include|append|insert|put)\b", lower):
        return "add_widget"
    return "general_modify"
