"""Generate a short email subject + body for a query result."""
from __future__ import annotations

import json
import logging
import re

from agent.llm_provider import LLMProvider
from agent.runtime.execution_budget import active_budget

DRAFT_SYSTEM_PROMPT = """You write short, professional business emails that \
share data results with a colleague.

Rules:
- Use ONLY the facts in the provided result. Never invent numbers or trends.
- The full table is attached/embedded automatically, so do not reproduce it.
- Subject: at most 10 words, specific to the question.
- Body: 2 to 4 short sentences, plain text, no greeting and no signature.
- Reply in exactly this format and nothing else:

SUBJECT: <subject>
BODY: <body>
"""

_PREVIEW_ROWS = 8
_providers: dict[str, LLMProvider] = {}
_LOG = logging.getLogger("atlas.email")


def _provider(name: str) -> LLMProvider:
    if name not in _providers:
        _providers[name] = LLMProvider(name)
    return _providers[name]


def _clean_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def fallback_draft(question: str, result: dict) -> dict:
    """Deterministic draft used when the LLM is unavailable."""
    row_count = result.get("row_count") or len(result.get("rows", []))
    topic = _clean_line(question).rstrip("?.! ") or "Data results"
    subject = topic if len(topic) <= 70 else topic[:67].rstrip() + "..."
    body = (
        f"Please find the results for: \"{_clean_line(question)}\". "
        f"The table below contains {row_count} row(s)."
    )
    return {"subject": subject, "body": body}


def generate_draft(
    question: str,
    result: dict,
    answer: str = "",
    provider: str = "ollama",
) -> dict:
    """Return {"subject": str, "body": str, "used_llm": bool}."""
    rows = result.get("rows", [])
    row_count = result.get("row_count") or len(rows)

    prompt = (
        f"USER QUESTION:\n{question}\n\n"
        f"ANSWER GIVEN IN CHAT:\n{answer}\n\n"
        f"RESULT ({row_count} rows total, first {min(len(rows), _PREVIEW_ROWS)} shown):\n"
        f"{json.dumps(rows[:_PREVIEW_ROWS], default=str)}\n"
    )

    try:
        from agent.inference.rust_transport import is_rust_transport_enabled, get_rust_transport
        if is_rust_transport_enabled() and str(provider).strip().lower() in {"ollama", "qwen"}:
            from uuid import uuid4
            from agent.inference.contracts import InferenceRequest
            from config import QWEN_MODEL
            budget = active_budget.get()
            parent_id = getattr(budget, "request_id", None) or uuid4().hex
            req = InferenceRequest(
                provider="qwen",
                model=QWEN_MODEL,
                messages=(
                    {"role": "system", "content": DRAFT_SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ),
                request_id=f"{parent_id}-email-{uuid4().hex[:8]}",
                correlation_id=str(parent_id),
                call_kind="email_content_generation",
                temperature=0.2,
                max_tokens=300,
                response_format="text",
            )
            raw = get_rust_transport().generate(req).content
        else:
            raw = _provider(provider).generate(DRAFT_SYSTEM_PROMPT, prompt, call_kind="email_content_generation")
        subject_match = re.search(r"SUBJECT:\s*(.+)", raw)
        body_match = re.search(r"BODY:\s*(.+)", raw, flags=re.DOTALL)

        subject = _clean_line(subject_match.group(1)) if subject_match else ""
        body = body_match.group(1).strip() if body_match else ""

        if not subject or not body:
            raise ValueError("Model returned an unexpected format.")

        return {"subject": subject[:150], "body": body, "used_llm": True}

    except Exception as exc:
        _LOG.warning("email_content_generation_failed request_id=%s category=%s error_type=%s",
                     getattr(active_budget.get(), "request_id", None),
                     "model_or_parse_failure", type(exc).__name__)
        draft = fallback_draft(question, result)
        draft["used_llm"] = False
        _LOG.info("email_content_fallback request_id=%s status=success",
                  getattr(active_budget.get(), "request_id", None))
        return draft
