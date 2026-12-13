"""Clause provenance, independent of wording and analytical correctness checks."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import hashlib

from agent.reasoning.analytical_ir import QuestionClause
from agent.verification.constraint_registry import Diagnostic, Status


def decompose_question(question: str) -> list[QuestionClause]:
    # AND, decimal points and quoted separators do not define new clauses.
    texts, start, quote = [], 0, None
    for pos, char in enumerate(question):
        apostrophe = char == "'" and quote is None and pos > 0 and question[pos - 1].isalnum()
        backslashes, before = 0, pos - 1
        while before >= 0 and question[before] == "\\":
            backslashes += 1; before -= 1
        if char in "\"'`" and not apostrophe and backslashes % 2 == 0:
            if quote == char:
                quote = None
            elif quote is None:
                quote = char
        if char in ";\n" and quote is None:
            if question[start:pos].strip():
                texts.append(question[start:pos].strip())
            start = pos + 1
    if question[start:].strip():
        texts.append(question[start:].strip())
    occurrences, clauses = Counter(), []
    for text in texts:
        normalized = " ".join(text.split())
        ordinal = occurrences[normalized]
        occurrences[normalized] += 1
        digest = hashlib.sha256(f"{normalized}\0{ordinal}".encode()).hexdigest()[:16]
        clauses.append(QuestionClause(id="clause_" + digest, text=text))
    return clauses


def migrate_legacy_associations(plan, question):
    """Only migrate unambiguous provenance; never invent missing operations.

    A legacy single-clause question has one possible provenance target. For
    multi-clause history only exact original evidence can recover provenance.
    Otherwise return diagnostics and require a new proposal.
    """
    migrated = deepcopy(plan)
    clauses = decompose_question(question)
    if migrated.version != "2.0":
        return migrated
    for req in migrated.requirements:
        if req.source_clause_ids:
            continue
        if len(clauses) == 1 or req.evidence.strip() == question.strip():
            req.source_clause_ids = [c.id for c in clauses]
        else:
            req.source_clause_ids = [c.id for c in clauses if req.evidence.strip() == c.text]
    migrated.question_clauses = clauses
    migrated.version = "2.1"
    return migrated


def clause_diagnostics(plan, question=""):
    clauses = decompose_question(question) if question else plan.question_clauses
    if not clauses:
        return []  # Historical direct infrastructure calls have no NL context.
    candidate = migrate_legacy_associations(plan, question) if plan.version == "2.0" and question else plan
    expected = {c.id: c.text for c in clauses}
    declared = {c.id: c.text for c in candidate.question_clauses}
    diagnostics = []

    def add(reason, *, clause=None, req=None):
        diagnostics.append(Diagnostic(constraint="clause_coverage", status=Status.INVALID,
            clause_id=clause, requirement=req, reason=reason,
            clause_text=expected.get(clause) if clause else None,
            evidence=["Association checked against deterministic question decomposition"],
            repair="Associate existing requirements with valid clause IDs and add genuinely omitted operations; preserve unaffected nodes"))

    if len(declared) != len(candidate.question_clauses) or declared != expected:
        add("Question clause context differs from the original request")
    covered = set()
    for req in candidate.requirements:
        if not req.source_clause_ids:
            add("Requirement has no source clause association", req=req.id)
        if len(set(req.source_clause_ids)) != len(req.source_clause_ids):
            add("Requirement repeats a source clause association", req=req.id)
        for clause_id in req.source_clause_ids:
            if clause_id not in expected:
                add("Requirement references an unknown clause ID", clause=clause_id, req=req.id)
            else:
                covered.add(clause_id)
    for clause_id in sorted(expected.keys() - covered):
        add("User-question clause is not associated with an analytical requirement", clause=clause_id)
    return diagnostics


class ClauseAssociationError(ValueError):
    def __init__(self, plan, diagnostics):
        self.plan, self.diagnostics = plan, diagnostics
        super().__init__("Analytical clause associations are incomplete or invalid")
