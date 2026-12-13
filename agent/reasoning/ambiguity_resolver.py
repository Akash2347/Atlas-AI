"""Persistable clarification state; user answers are evidence, never implicit consent."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import re
from time import time
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field

from agent.reasoning.analytical_ir import AnalyticalPlan, StrictModel


class ClarificationResponse(StrictModel):
    kind: Literal["source_scope", "metric_definition", "temporal_definition", "analytical_definition"]
    targets: list[str] = Field(min_length=1)
    value: str = Field(min_length=1)


def starts_new_analysis(question):
    from agent.planner import QueryPlanner
    return not QueryPlanner._is_contextual_followup(question) and bool(re.match(
        r"\s*(?:please\s+)?(?:find|show|list|identify|compare|which|what|who|when|where|why|how|"
        r"calculate|compute|rank|count|summarize|analyse|analyze|display|give|select)\b", question, re.I))


def unavailable_evidence_reason(reason, constraint="analytical_definition"):
    """Present a terminal evidence gap while retaining internal diagnostic detail."""
    metric = re.fullmatch(r"Which inspected measure or approved definition establishes the requested metric '(.+)'\?", reason)
    if metric:
        return "No inspected measure or verified definition establishes metric '" + metric[1] + "'."
    aggregation = re.fullmatch(r"How should '(.+)' be aggregated at the requested grouping grain\?", reason)
    if aggregation:
        return "No verified aggregation policy establishes '" + aggregation[1] + "' at the requested grouping grain."
    if reason == "Which inspected quantity measure establishes the requested sold-unit ranking?":
        return "No inspected quantity measure establishes the requested sold-unit ranking."
    if reason == "How should the requested metrics be combined or prioritized for ranking?":
        return "No verified policy establishes how the requested metrics are combined or prioritized for ranking."
    if reason == "Which column and direction define the requested top records?":
        return "No verified column and direction establish the requested top-record ordering."
    if reason == "How many records should the ordered selection contain?":
        return "The requested ordered selection has no established row limit."
    if reason == "What exact time window should this analysis use?":
        return "No exact time window is established for this analysis."
    if reason == "Should the requested dispersion use the sample or population definition?":
        return "No verified sample or population definition establishes the requested dispersion."
    if reason == "Which explicit rule and threshold define the requested anomaly?":
        return "No verified anomaly rule and threshold are established."
    if "?" in reason or re.match(r"\s*(?:which|what|how|should|please|specify|choose|select|provide|define|supply)\b", reason, re.I):
        prefix = re.split(r"[.;]\s*(?:which|what|how|should)\b", reason, maxsplit=1, flags=re.I)
        if len(prefix) == 2:
            return prefix[0].rstrip('.') + "."
        names = re.findall(r"'([^']+)'", reason)
        label = constraint.replace("_clarification", "").replace("_", " ")
        return "The available evidence does not establish the required " + label + (
            " for " + ", ".join(repr(name) for name in names) if names else "") + "."
    return reason


def source_scope_question(text):
    return bool(re.search(r"\b(?:which\s+(?:single\s+)?|(?:choose|select|specify)\s+(?:(?:a|the)\s+)?)"
        r"(?:database|table|spreadsheet|source)\b(?!\s+column\b)", text, re.I))


def apply_clarifications(schema, responses):
    """Apply user definitions to this request only; never mutate workspace metadata."""
    result = deepcopy(schema)
    for item in responses:
        response = ClarificationResponse.model_validate(item)
        if response.kind == "metric_definition":
            for target in response.targets:
                result.setdefault("verified_definitions", {})[target] = response.value
        elif response.kind == "temporal_definition":
            result.setdefault("temporal_metadata", {}).setdefault("clarification_texts", []).append(response.value)
            value = re.sub(r"^(?:use|timezone(?:\s+is)?)\s+", "", response.value.strip().rstrip("."), flags=re.I)
            try: timezone = ZoneInfo(value)
            except (ZoneInfoNotFoundError, ValueError): continue
            result.setdefault("temporal_metadata", {})["timezone"] = timezone.key
    return result


@dataclass
class PendingAnalysis:
    question: str
    schema_fingerprint: str
    history: list
    plan: AnalyticalPlan | None
    questions: list[str]
    scope: str
    mode: str = "exploratory"
    id: str = field(default_factory=lambda: uuid4().hex)
    created: float = field(default_factory=time)
    clarification_kind: str | None = None
    clarification_targets: list[str] = field(default_factory=list)
    responses: list[dict] = field(default_factory=list)

    def response(self, value):
        return ClarificationResponse(kind=self.clarification_kind or "analytical_definition",
            targets=self.clarification_targets or ["analysis"], value=value.strip())

    def to_dict(self):
        return {"id": self.id, "question": self.question, "schema_fingerprint": self.schema_fingerprint,
                "history": self.history, "plan": self.plan.model_dump(mode="json") if self.plan else None,
                "questions": self.questions, "scope": self.scope, "mode": self.mode, "created": self.created,
                "clarification_kind": self.clarification_kind,
                "clarification_targets": self.clarification_targets, "responses": self.responses}

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        data["mode"] = "exploratory"
        if data.get("clarification_kind") is None and not data.get("plan"):
            if any(source_scope_question(text) for text in data.get("questions", [])):
                data["clarification_kind"] = "source_scope"
        if data.get("plan"):
            data["plan"] = AnalyticalPlan.model_validate_json(__import__("json").dumps(data["plan"]))
        if data.get("clarification_kind") not in {None, "source_scope", "metric_definition", "temporal_definition", "analytical_definition"}:
            raise ValueError("Unknown clarification target kind")
        data["responses"] = [ClarificationResponse.model_validate(item).model_dump() for item in data.get("responses", [])]
        return cls(**data)


def clarification_questions(report):
    # Group repeated diagnostics; expose reasons/verified operations, never model thoughts.
    return list(dict.fromkeys(d.reason for d in report.failures
                             if d.status.value == "UNRESOLVED" and d.category == "USER_AMBIGUITY"))


def ground_verified_definitions(plan, schema, question="", history=None):
    """Bind only exact authoritative metadata, never a model's confidence claim."""
    from agent.verification.question_constraints import metric_resolution_schema
    schema = metric_resolution_schema(question, schema)
    verified = schema.get("verified_definitions") or {}
    context = "\n".join(str(m.get("content", "")) for m in history or [] if m.get("role") == "user")
    mapping, resolved = {}, {}
    for original in plan.definitions:
        definition = deepcopy(original)
        direct_user_evidence = bool(definition.evidence and definition.text and (
            (definition.origin == "question" and definition.evidence in question and definition.text in definition.evidence)
            or (definition.origin == "context" and definition.evidence in context and definition.text in definition.evidence)))
        matches = [key for key, text in verified.items() if text == definition.text]
        if not definition.text and definition.id in verified:
            matches = [definition.id]
        if not direct_user_evidence and len(matches) == 1:
            identifier = matches[0]
            definition.id, definition.origin = identifier, "metadata"
            definition.text, definition.evidence = verified[identifier], "Verified workspace metadata"
        mapping[original.id] = definition.id
        if definition.id in resolved:
            if resolved[definition.id].text != definition.text:
                raise ValueError("Conflicting analytical definition bindings cannot be merged")
            resolved[definition.id].requirements = sorted(set(resolved[definition.id].requirements + definition.requirements))
        else:
            resolved[definition.id] = definition
    plan.definitions = list(resolved.values())
    for node in plan.nodes:
        node.definitions = list(dict.fromkeys(mapping.get(key, key) for key in node.definitions))
    return plan
