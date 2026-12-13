"""Schema-grounded deterministic planning for complete, simple record requests.

Only a fully recognized request is compiled here; all other questions retain
Atlas's structured-model planning path. No dataset identifiers are hardcoded.
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
import re

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    NamedExpression,
    Node,
    Order,
    OutputContract,
    OutputField,
    Requirement,
)
from agent.reasoning.clause_coverage import decompose_question
from agent.verification.plan_verifier import type_family


@dataclass
class PlanningDecision:
    plan: AnalyticalPlan | None = None
    questions: list[str] = field(default_factory=list)
    ordering_summary: str | None = None
    strategy: str = "model"
    requires_schema_refresh: bool = False
    unresolved_source: dict | None = None


def words(text):
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", str(text))
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return tuple(re.findall(r"[^\W_]+", text.casefold()))


def source_aliases(source, metadata):
    aliases = {words(source.table), words(metadata.get("name", source.table))}
    if source.kind == "excel":
        filename, sep, sheet = source.table.partition("::")
        stem = Path(filename).stem
        stem = re.sub(r"[_\-\s]+[0-9a-f]{8,}$", "", stem, flags=re.I)
        aliases.update({words(filename), words(stem)})
        if sep:
            aliases.add(words(sheet))
    return aliases - {()}


def bind_source_reference(reference, schema):
    """Resolve a complete source address from unique discovered aliases only.

    Both the namespace and table must identify the same authorized source. A
    unique table alone never authorizes changing an unknown database namespace.
    """
    from agent.reasoning.requirements import source_catalog
    catalog = source_catalog(schema)
    if any(source == reference for source, _ in catalog):
        return reference
    def matches(value, aliases):
        target = words(value)
        return bool(target) and (target in aliases or "".join(target) in {"".join(a) for a in aliases})
    candidates = []
    for source, metadata in catalog:
        aliases = source_aliases(source, metadata)
        if not matches(reference.table, aliases):
            continue
        if source.kind == "sql":
            db = schema["sql"]["databases"][source.source_id]
            namespaces = {words(source.source_id), words(db.get("label", "")), words(db.get("database_name", ""))} - {()}
        else:
            namespaces = aliases | {words(source.source_id)}
        if matches(reference.source_id, namespaces):
            candidates.append(source)
    exact = [source for source in candidates if source.table == reference.table]
    candidates = exact or candidates
    return candidates[0] if len(candidates) == 1 else None


def resolve_scope(scope, catalog, schema):
    from agent.runtime.execution_budget import active_budget
    budget = active_budget.get()
    with budget.stage("source_routing") if budget else nullcontext():
        return _resolve_scope(scope, catalog, schema)


def _resolve_scope(scope, catalog, schema):
    target = words(scope or "")
    if not target:
        return catalog
    exact = [(s, m) for s, m in catalog if target in source_aliases(s, m)]
    if exact:
        return exact
    # Strip only presentation wrappers; never discard semantic constraints.
    variants = {target}
    wrappers = {"the", "my", "our", "table", "sheet", "file", "data", "dataset"}
    for _ in range(len(target)):
        expanded = set(variants)
        for variant in variants:
            if variant and variant[0] in wrappers:
                expanded.add(variant[1:])
            if variant and variant[-1] in wrappers:
                expanded.add(variant[:-1])
        if expanded == variants:
            break
        variants = expanded
    exact = [(s, m) for s, m in catalog if variants.intersection(source_aliases(s, m))]
    if exact:
        return exact
    # Servers can normalize identifier case, removing CamelCase boundaries.
    # Compare full identifiers without presentation separators, retaining all
    # collisions so an ambiguous spelling can never select an arbitrary table.
    compact = {"".join(v) for v in variants if v}
    exact = [(s, m) for s, m in catalog
             if compact.intersection({"".join(a) for a in source_aliases(s, m)})]
    if exact:
        return exact
    if variants.intersection({("database",), ("db",)}):
        return [(s, m) for s, m in catalog if s.kind == "sql"]
    selected = []
    for dbid, db in ((schema.get("sql") or {}).get("databases") or {}).items():
        db_aliases = {words(dbid), words(db.get("label", "")), words(db.get("database_name", ""))} - {()}
        if any(v in db_aliases or (v[-1:] == ("database",) and v[:-1] in db_aliases) for v in variants):
            selected.extend((s, m) for s, m in catalog if s.kind == "sql" and s.source_id == dbid)
    return selected


def verified_keys(metadata):
    """Return only schema-certified unique keys; prioritize primary keys.

    A unique index is eligible only if metadata marks it as verified and
    unfiltered and all indexed columns are known non-null. This is deliberately
    conservative: inferred or sample-data uniqueness is not proof.
    """
    columns = metadata.get("columns") or {}
    primary = [c for c, info in columns.items()
               if isinstance(info, dict) and info.get("pk", info.get("primary_key", False))]
    # Some connectors provide table-level PK metadata instead of per-column flags.
    declared_pk = metadata.get("primary_key")
    if not primary and isinstance(declared_pk, (list, tuple)):
        primary = [c for c in declared_pk if c in columns]
        if len(primary) != len(declared_pk):
            primary = []
    if metadata.get("primary_key_is_unique") is False:
        primary = []
    keys = [primary] if primary else []
    constraints = metadata.get("unique_constraints") or []
    for item in constraints:
        if not isinstance(item, dict) or item.get("is_filtered"):
            continue
        names = item.get("column_names") or []
        if (names and all(c in columns and isinstance(columns[c], dict)
                          and columns[c].get("nullable") is False for c in names)
                and names not in keys):
            keys.append(list(names))
    # Primary key is preferred; otherwise choose a stable, metadata-only order.
    return keys[:1] + sorted(keys[1:], key=lambda key: (len(key), tuple(map(str.casefold, key)))) if primary else sorted(
        keys, key=lambda key: (len(key), tuple(map(str.casefold, key)))
    )


def identifier_pattern(identifier):
    tokens = words(identifier)
    readable = r"[\s_]+".join(re.escape(t) for t in tokens)
    return r'[`"\[]?(?:' + re.escape(identifier) + "|" + readable + r')[`"\]]?'


def parse_order(text, columns, ref):
    result, position = [], 0
    while position < len(text):
        matches = []
        for column in columns:
            match = re.match(identifier_pattern(column) +
                             r"(?:\s+(ascending|descending|asc|desc))?(?=\s*(?:,|\band\b|$))",
                             text[position:], re.I)
            if match:
                matches.append((column, match))
        if len(matches) != 1:
            return None
        column, match = matches[0]
        result.append(Order(expression=col(ref, column),
                            descending=(match[1] or "").casefold() in {"descending", "desc"}))
        position += match.end()
        separator = re.match(r"\s*(?:,|\band\b)\s*", text[position:], re.I)
        if separator:
            position += separator.end()
    return result


@dataclass(frozen=True)
class RecordGrammar:
    name: str
    pattern: str


RECORD_GRAMMARS = (
    RecordGrammar("count", r"(?:how many|count)(?:\s+(?:total|all))?\s+(?:records|rows|entries)(?:\s+(?:are|exist))?(?:\s+there)?(?:\s+(?:in|from)\s+(?P<scope>.+))?"),
    RecordGrammar("count", r"(?:what is|show(?: me)?|give(?: me)?)\s+(?:the\s+)?(?:total\s+)?(?:number|count)\s+of\s+(?:records|rows|entries)(?:\s+(?:in|from)\s+(?P<scope>.+))?"),
    RecordGrammar("records", r"(?:show|list|display|select|preview)(?:\s+me)?\s+(?:the\s+)?(?:(?P<position>first|last|top|any)\s+)?(?:(?P<limit>\d+)\s+)?(?:all\s+)?(?:records|rows|entries|\*)(?:\s+(?:from|in)\s+(?P<scope>.+))?"),
)


def resolve_deterministic(question, schema, history=None, *, mode="exploratory", source_override=None):
    from agent.reasoning.requirements import source_catalog, _legacy_deterministic_plan, requirement_id

    if mode not in {"strict", "exploratory"}:
        raise ValueError("Unknown analytical verification mode")
    mode = "exploratory"  # Legacy callers migrate to the single application policy.
    if len(decompose_question(question)) != 1:
        return PlanningDecision()
    if schema.get("verified_definitions"):
        from agent.reasoning.schema_operators import ranking_policy_questions
        questions = ranking_policy_questions(question, schema, history)
        if questions:
            return PlanningDecision(questions=questions, strategy="ranking_policy_clarification")

    existing = _legacy_deterministic_plan(question, schema, allow_named_count=not history) if source_override is None else None
    if existing is not None:
        existing.mode = mode
        return PlanningDecision(plan=existing, strategy="explicit_relational")

    if source_override is None:
        from agent.reasoning.calendar_comparison import deterministic_calendar_plan
        calendar = deterministic_calendar_plan(question, schema, history)
        if calendar is not None:
            return PlanningDecision(plan=calendar, strategy="bound_calendar_comparison")

    text = re.sub(r"^please\s+", "", question.strip().rstrip("?.").strip(), flags=re.I)
    matches = [(rule, re.fullmatch(rule.pattern, text, re.I)) for rule in RECORD_GRAMMARS]
    matches = [(rule, match) for rule, match in matches if match]
    if len(matches) != 1:
        from agent.reasoning.schema_operators import resolve_schema_operators
        return resolve_schema_operators(question, schema, history)
    rule, match = matches[0]
    options = match.groupdict()
    scope, order_text = options.get("scope"), None
    if scope is None and history:
        # Do not ignore possible context-dependent source/filter references.
        return PlanningDecision()

    catalog = source_catalog(schema)
    candidates = ([(s, m) for s, m in catalog if s == source_override]
                  if source_override is not None else resolve_scope(scope, catalog, schema))
    if not candidates and scope:
        split = re.fullmatch(r"(.+?)\s+(?:ordered|sorted|order|sort)\s+by\s+(.+)", scope, re.I)
        if split:
            scope, order_text = split.groups()
            candidates = resolve_scope(scope, catalog, schema)
    if not candidates and scope and re.search(r"\b(by|where|with|after|before|since|between|join|each|every|both|across|combined)\b", scope, re.I):
        return PlanningDecision()
    if len(candidates) != 1:
        choices = ", ".join(f"{s.source_id} / {s.table}" for s, _ in (candidates or catalog)[:8])
        return PlanningDecision(strategy="source_unresolved", requires_schema_refresh=not candidates and bool(scope),
            unresolved_source={"reason": "The requested record population does not identify one independently supported source scope",
                               "candidates": choices})

    source, metadata = candidates[0]
    rid = requirement_id(question)
    clauses = decompose_question(question)
    req = Requirement(id=rid, kind="metric" if rule.name == "count" else "output", text=question,
                      evidence=question, source_clause_ids=[c.id for c in clauses])
    nodes = [Node(id="source", kind="source", source=source)]
    ordering_summary = None

    if rule.name == "count":
        nodes.append(Node(id="answer", kind="aggregate", inputs=["source"], requirements=[rid], nulls="ignore",
                          expressions=[NamedExpression(name="count", expression=Expression(kind="aggregate", op="count"),
                                                       requirements=[rid])]))
        fields = [OutputField(name="count", dtype="integer", nullable=False, requirements=[rid])]
        contract = OutputContract(fields=fields)
    else:
        limit = int(options["limit"]) if options.get("limit") is not None else None
        if limit is not None and not 1 <= limit <= 2**63 - 1:
            return PlanningDecision(questions=["Specify a positive row limit representable as a 64-bit integer."],
                                    strategy="limit_clarification")
        position, keys = options.get("position"), verified_keys(metadata)
        if position and limit is None:
            return PlanningDecision(questions=["How many records should the ordered selection contain?"],
                                    strategy="limit_clarification")
        if limit is not None and not order_text and not position:
            ordering_summary = "No order was requested; this is a limited set of records, not a first/last ranking."
        order = parse_order(order_text, metadata["columns"], "source") if order_text else []
        if order_text and not order:
            return PlanningDecision()
        if position == "top" and not order:
            return PlanningDecision(questions=["Which column and direction define the requested top records?"],
                                    strategy="order_clarification")

        if position in {"first", "last"}:
            if not order and keys:
                selected = keys[0]
                order = [Order(expression=col("source", c), descending=position == "last") for c in selected]
                ordering_summary = ("Rows selected by the declared unique key (" + ", ".join(selected) +
                                    "); this does not imply chronological order.")
            if not order:
                if mode == "exploratory" and position == "first":
                    ordering_summary = ("Exploratory preview: no verified unique ordering key exists; "
                                        "the returned rows have no guaranteed order and are not chronologically first.")
                else:
                    return PlanningDecision(questions=[
                        "No verified stable ordering is available. Which meaningful column should define " + position + "?"
                    ], strategy="order_clarification")
            else:
                ordered_columns = {o.expression.name for o in order}
                if not any(set(key) <= ordered_columns for key in keys):
                    # Extend an explicitly chosen ordering using a verified key.
                    if keys:
                        key = keys[0]
                        direction = order[-1].descending
                        order.extend(Order(expression=col("source", c), descending=direction)
                                     for c in key if c not in ordered_columns)
                        ordering_summary = ("Stable tie-breaker added from verified unique key (" +
                                            ", ".join(key) + "); this does not imply chronological order.")
                    else:
                        return PlanningDecision(questions=[
                            "The requested ordering has no verified unique tie-breaker; which ordering is intended?"
                        ], strategy="order_clarification")

        input_id = "source"
        if position == "last" and order_text:
            nodes.append(Node(id="selection", kind="sort", inputs=["source"], requirements=[rid], limit=limit,
                              order_by=[Order(expression=o.expression, descending=not o.descending,
                                              nulls="first" if o.nulls == "last" else "last") for o in order]))
            input_id, limit = "selection", None
            order = [Order(expression=col(input_id, o.expression.name), descending=o.descending, nulls=o.nulls)
                     for o in order]
        nodes.append(Node(id="answer", kind="output", inputs=[input_id], requirements=[rid], limit=limit,
                          order_by=order,
                          expressions=[NamedExpression(name=c, expression=col(input_id, c), requirements=[rid])
                                       for c in metadata["columns"]]))
        fields = [OutputField(name=c, dtype=type_family(info.get("type") if isinstance(info, dict) else info),
                              requirements=[rid]) for c, info in metadata["columns"].items()]
        contract = OutputContract(fields=fields, max_rows=int(options["limit"]) if options.get("limit") else None)
    req.outputs = [f.name for f in fields]
    return PlanningDecision(
        plan=AnalyticalPlan(version="2.1", question_clauses=clauses, requirements=[req], nodes=nodes,
                            output="answer", contract=contract, mode=mode),
        ordering_summary=ordering_summary, strategy=rule.name,
    )
